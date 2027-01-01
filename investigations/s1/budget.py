"""Run the combined fixture under a disposable systemd user scope on Linux."""
import argparse
import errno
import hashlib
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid

here = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify_limit(leaf):
    # Independently exercise enforcement before the anchor receives an empty leaf.
    child = os.fork()
    if child == 0:
        try:
            (leaf / "cgroup.procs").write_text(str(os.getpid()))
            try:
                extra = os.fork()
            except OSError as exc:
                os._exit(0 if exc.errno == errno.EAGAIN else 2)
            if not extra:
                os._exit(0)
            os.waitpid(extra, 0)
        finally:
            os._exit(1)
    require(os.waitpid(child, 0)[1] == 0, "second task did not get EAGAIN")
    events = dict(line.split() for line in (leaf / "pids.events").read_text().splitlines())
    require(events["max"] == "1", "expected exactly one PID limit denial")
    require(not (leaf / "cgroup.procs").read_text(), "limit test left a task")
    print("control: second fork denied with EAGAIN, pids.events max=1", flush=True)


LIMITS = {"cpu.max": "20000 100000", "memory.max": str(32 << 20), "memory.swap.max": "0"}


def counters(leaf, name):
    return {k: int(v) for k, v in (line.split() for line in (leaf / name).read_text().splitlines())}


def check_limits(leaf):
    for name, expected in LIMITS.items():
        require((leaf / name).read_text().strip() == expected, f"unexpected {name}")


def load_child(leaf, memory):
    # Only the control process is subject to the hard caps. Bound both
    # workloads independently in case the controller fails to enforce them.
    child = os.fork()
    if not child:
        try:
            signal.alarm(15)
            (leaf / "cgroup.procs").write_text(str(os.getpid()))
            if memory:
                pages = bytearray(48 << 20)
                for i in range(0, len(pages), 4096):
                    pages[i] = 1
            else:
                until = time.process_time_ns() + 120_000_000
                while time.process_time_ns() < until:
                    hashlib.sha256(bytes(4096)).digest()
            os._exit(0)
        finally:
            os._exit(1)
    status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    require(not (leaf / "cgroup.procs").read_text(), "control left a task")
    return status


def verify_resources(leaf):
    for name, value in LIMITS.items():
        (leaf / name).write_text(value)
    check_limits(leaf)
    print("limits:", *(f"{k}={v}" for k, v in LIMITS.items()), flush=True)
    before = counters(leaf, "cpu.stat")
    require(load_child(leaf, False) == 0, "CPU control failed")
    after = counters(leaf, "cpu.stat")
    delta = {key: after[key] - before[key] for key in ("usage_usec", "nr_throttled", "throttled_usec")}
    require(delta["nr_throttled"] > 0 and delta["throttled_usec"] > 0, "no CPU throttling")
    print("CPU control:", delta, flush=True)

    before = counters(leaf, "memory.events.local")
    require(load_child(leaf, True) == -signal.SIGKILL, "expected cgroup OOM kill")
    after = counters(leaf, "memory.events.local")
    delta = {key: after[key] - before[key] for key in ("max", "oom", "oom_kill")}
    require(delta["max"] > 0 and delta["oom"] > 0 and delta["oom_kill"] == 1,
            "expected one local memory limit kill")
    print("memory control: SIGKILL", delta, flush=True)


def scoped(unit, host, digest, controllers, suite):
    require(re.fullmatch(r"bloodkube-s2-[0-9a-f]{32}\.scope", unit), "unexpected unit name")
    path = Path("/proc/self/cgroup").read_text().strip()
    require(path.startswith("0::/") and path.endswith("/" + unit), "unexpected cgroup")
    root = Path("/sys/fs/cgroup") / path[4:]
    require((root / "cgroup.procs").read_text().split() == [str(os.getpid())],
            "expected a private scope")
    missing = set(controllers).difference((root / "cgroup.controllers").read_text().split())
    if missing:
        print("BLOCKED: missing delegated controllers", sorted(missing), file=sys.stderr)
        sys.exit(77)
    # Keep the scope root free of tasks before enabling child controllers.
    runner = root / "runner"
    runner.mkdir()
    (runner / "cgroup.procs").write_text(str(os.getpid()))
    (root / "cgroup.subtree_control").write_text(" ".join("+" + name for name in controllers))
    leaf = root / "probe"
    leaf.mkdir()
    try:
        (leaf / "pids.max").write_text("1")
        verify_limit(leaf)
        if "cpu" in controllers:
            verify_resources(leaf)
            check_limits(leaf)
            events = counters(leaf, "memory.events.local")
            cpu = counters(leaf, "cpu.stat")
        # Configure only a private network namespace. Keep a nonzero UID for
        # the probe's nested UID map, then discard the setup capabilities.
        isolated = [
            "unshare", "--map-current-user", "--keep-caps", "--net",
            "sh", "-ec", 'ip link set lo up; ip -brief link; exec setpriv '
            '--inh-caps=-all --ambient-caps=-all --bounding-set=-all --no-new-privs "$@"',
            "budget", sys.executable, "-I",
        ]
        scripts = {
            "default": ["probe.py"],
            "contracts": ["probe.py", "s3probe.py", "ownerprobe.py"],
            "owner-only": ["ownerprobe.py"],
        }
        for script in scripts[suite]:
            subprocess.run([*isolated, str(here / script), str(host), "--manifest", digest],
                           env=dict(os.environ, S2_TEST_LEAF=str(leaf)), check=True)
        if suite == "contracts":
            subprocess.run([*isolated, str(here / "s4probe.py"), str(host)], check=True)
        if "cpu" in controllers:
            check_limits(leaf)
            require(counters(leaf, "memory.events.local") == events, "probe hit memory limit")
            used = counters(leaf, "cpu.stat")["usage_usec"] - cpu["usage_usec"]
            require(used > 0, "probe CPU time not accounted")
            print(f"probe: CPU usage {used} us, no additional memory events")
        require(not (leaf / "cgroup.procs").read_text(), "probe leaf still occupied")
        require((leaf / "pids.current").read_text().strip() == "0", "PID charge remains")
    finally:
        leaf.rmdir()
    print("cleanup: probe leaf empty, pids.current=0, removed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("host", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--resources", action="store_true",
                        help="also verify CPU throttling and a cgroup-local memory kill")
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument("--contracts", dest="suite", action="store_const", const="contracts",
                       help="also run S3 Pod streams, live owner recovery and S4 crash replay")
    suite.add_argument("--owner-only", dest="suite", action="store_const", const="owner-only",
                       help="run only live owner recovery after the budget controls")
    parser.set_defaults(suite="default")
    parser.add_argument("--scope", help=argparse.SUPPRESS)
    args = parser.parse_args()
    arch = {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
    host = args.host.resolve()
    lines = args.manifest.read_text().splitlines()
    checksum, = [line.split()[0] for line in lines if line.endswith(f"  .blood/work/{arch}-host")]
    digest, = [line.split()[1] for line in lines if line.startswith(f"linux/{arch} sha256:")]
    require(hashlib.sha256(host.read_bytes()).hexdigest() == checksum, "host digest mismatch")
    require(os.getuid() != 0, "run as an ordinary user")
    controllers = ["pids", "cpu", "memory"] if args.resources else ["pids"]
    if args.scope:
        scoped(args.scope, host, digest, controllers, args.suite)
        return
    unit = "bloodkube-s2-" + uuid.uuid4().hex + ".scope"
    print(platform.release(), arch, "ELF sha256", checksum, flush=True)
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as scratch:
        result = subprocess.run([
            "systemd-run", "--user", "--scope", "--collect", "--quiet",
            "--unit=" + unit, "--property=Delegate=" + " ".join(controllers), sys.executable, "-I",
            str(Path(__file__).resolve()), str(host), str(args.manifest.resolve()), "--scope", unit,
            *(["--" + args.suite] if args.suite != "default" else []),
            *(["--resources"] if args.resources else []),
        ], env=dict(os.environ, TMPDIR=scratch))
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
