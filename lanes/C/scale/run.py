#!/usr/bin/env python3
"""Stage, test, build and run the C11 controller benchmark as an ordinary user."""
import argparse, hashlib, json, os, pathlib, platform, resource, shutil, statistics
import subprocess, sys, tempfile, time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SOURCES = ["package.blood", "s3_v0.blood", "lanes/C/control.blood", "lanes/C/projection.blood"]
HARNESS = ["bench.blood.in", "tests.blood.in", "run.py"]
OPS = 20
# name, Pods, replicas per Deployment, churn cycles, repetitions
FULL = [("spread-100", 100, 10, 2000, 3), ("spread-1000", 1000, 10, 500, 3),
        ("spread-10000", 10000, 10, 60, 3), ("single-100", 100, 100, 2000, 3),
        ("single-1000", 1000, 1000, 100, 3), ("single-10000", 10000, 10000, 3, 3),
        ("soak-10000", 10000, 10, 300, 1)]
QUICK = [("spread-100", 100, 10, 60, 1), ("spread-1000", 1000, 10, 60, 1), ("single-1000", 1000, 1000, 10, 1)]
MEMORY = 1 << 30
RSS_LIMIT = 64 << 20
PAGE = os.sysconf("SC_PAGE_SIZE")
STABLE = ["creates", "binds", "duplicates_rejected", "stale_rejected", "checks", "final_residue", "snapshot_bytes"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def limits():
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def measure(exe, pods, replicas, cycles):
    start = time.monotonic()
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen([exe, *map(str, (pods, replicas, cycles, OPS))], stdout=out, preexec_fn=limits)
        _, status, used = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
        if p.returncode:
            sys.exit(f"benchmark exited {p.returncode} for {pods}/{replicas}")
        out.seek(0)
        r = json.load(out)
    r["process"] = {"wall_s": time.monotonic() - start, "cpu_s": used.ru_utime + used.ru_stime,
                    "peak_rss_bytes": r["peak_rss_kib"] * 1024, "involuntary_switches": used.ru_nivcsw}
    r["loadavg_1m"] = os.getloadavg()[0]
    return r


def accept(name, r):
    """Conditions beyond those that already abort the Blood process."""
    bad = []
    if r["creates"] != r["binds"]: bad.append("creates differ from binds")
    if r["final_residue"]: bad.append("residue after cleanup")
    if r["noop"]["pods"]: bad.append("resync created Pods")
    if r["process"]["peak_rss_bytes"] > RSS_LIMIT: bad.append("peak RSS above limit")
    for s in r["samples"]:
        if s["cursors"] != r["pods"] or s["bindings"] != r["pods"] or s["rows"] != r["workloads"]:
            bad.append(f"state drift at cycle {s['cycle']}")
    rss = [s["rss_pages"] for s in r["samples"]]
    half = len(rss) // 2
    if half >= 10:
        r["rss_second_half_ratio"] = max(rss[half:]) / max(rss[:half])
        if r["rss_second_half_ratio"] > 1.10: bad.append("RSS still growing in second half")
    if bad: sys.exit(f"{name}: " + "; ".join(bad))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="small sizes, one repetition")
    ap.add_argument("--output", type=pathlib.Path, help="write the JSON evidence here")
    a = ap.parse_args()
    blood = os.environ.get("BLOOD") or shutil.which("blood")
    if not blood: sys.exit("set BLOOD to a compiler")
    # Pin the real path so an updater cannot switch compilers midway.
    blood = os.path.realpath(blood)
    env = dict(os.environ, BLOOD_OFFLINE="1", BLOOD_NO_VERDICT_CACHE="1")
    env.setdefault("BLOOD_JOBS", "4")
    before = {s: digest(ROOT / s) for s in SOURCES}
    results = {}
    with tempfile.TemporaryDirectory(prefix="c11-") as tmp:
        stage = pathlib.Path(tmp)
        for s in SOURCES: shutil.copy(ROOT / s, stage)
        shutil.copy(HERE / "bench.blood.in", stage / "bench.blood")
        shutil.copy(HERE / "tests.blood.in", stage / "bench_tests.blood")
        def tool(*args):
            p = subprocess.run([blood, *args], cwd=stage, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            print(p.stdout.strip(), flush=True)
            if p.returncode: sys.exit(p.returncode)
            return p.stdout.strip()
        version = tool("--version")
        tool("check")
        tests = tool("test")
        tool("build", "bench.blood", "--release", "-o", "bench")
        exe = stage / "bench"
        binary = digest(exe)
        for name, pods, replicas, cycles, reps in QUICK if a.quick else FULL:
            runs = []
            for _ in range(reps):
                r = measure(exe, pods, replicas, cycles)
                accept(name, r)
                runs.append(r)
            for key in STABLE:
                if len({r[key] for r in runs}) != 1: sys.exit(f"{name}: {key} differs between repetitions")
            results[name] = runs
            def mid(f): return statistics.median(f(r) for r in runs)
            def lat(k, q): return mid(lambda r: r[k][q]) / 1e3
            c = lambda r: r["churn"]
            print(f"{name:13} create p50/p99 {lat('create_latency','p50_ns'):.0f}/{lat('create_latency','p99_ns'):.0f} us"
                  f" | replace {lat('replace','p50_ns'):.0f}/{lat('replace','p99_ns'):.0f} us"
                  f" | create {mid(lambda r: r['pods']*1e9/r['create']['wall_ns']):.0f} Pods/s"
                  f" | churn {mid(lambda r: c(r)['pods']*1e9/c(r)['wall_ns']):.0f} Pods/s wall"
                  f" {mid(lambda r: c(r)['pods']*1e9/c(r)['cpu_ns']):.0f} cpu"
                  f" | {runs[0]['creates']} creates | peak {max(r['process']['peak_rss_bytes'] for r in runs)/2**20:.1f} MiB",
                  flush=True)
    if before != {s: digest(ROOT / s) for s in SOURCES}: sys.exit("controller source changed during the run")
    if a.output:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True).stdout.strip()
        model = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), "unknown")
        doc = {"commit": commit, "compiler": version, "compiler_build": pathlib.Path(blood).parent.name,
               "tests": tests, "binary_sha256": binary, "sources": before,
               "harness": {h: digest(HERE / h) for h in HARNESS},
               "host": {"machine": platform.machine(), "kernel": platform.release(), "cpu": model, "cpus": os.cpu_count(), "page_size": PAGE},
               "ops_per_cycle": OPS, "results": results}
        a.output.parent.mkdir(parents=True, exist_ok=True)
        a.output.write_text(json.dumps(doc, separators=(",", ":")) + "\n")
    print("PASS")


if __name__ == "__main__":
    main()
