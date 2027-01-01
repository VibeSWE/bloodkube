"""Require native C10 reports, full controller scale and 72 hours per architecture."""
import argparse
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "lanes/Q"))
sys.path.insert(0, str(ROOT / "lanes/C"))
from check_log import read_report
from scale import run as scale


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_scale(doc, machine):
    require(doc["host"]["machine"] == machine, "wrong benchmark machine")
    for section, base, paths in [("sources", ROOT, scale.SOURCES),
                                 ("harness", scale.HERE, scale.HARNESS)]:
        require(doc[section] == {p: scale.digest(base / p) for p in paths},
                f"benchmark {section} changed")
    require(doc["ops_per_cycle"] == scale.OPS, "wrong operations per cycle")
    for name, pods, replicas, cycles, repeat in scale.FULL:
        runs = doc["results"].get(name, [])
        require(len(runs) == repeat, f"incomplete {name}")
        for run in runs:
            require((run["pods"], run["replicas"], run["cycles"]) == (pods, replicas, cycles),
                    f"wrong workload for {name}")
            require(run["samples"] and run["checks"] and run["creates"] >= pods, f"empty {name}")
            scale.accept(name, run)
        for key in scale.STABLE:
            require(len({r[key] for r in runs}) == 1, f"{name} unstable {key}")


def verify_live(path, machine, candidate):
    report = read_report(path)
    require(report["host"]["machine"] == machine, "wrong endurance machine")
    for name in ("endurance.py", "gate.py"):
        require(report["harness"][name] == scale.digest(HERE / "endurance" / name),
                f"{name} changed during qualification")
    subprocess.run([sys.executable, "-B", HERE / "endurance/gate.py", path,
                    "--sha256", candidate, "--require-acceptance"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, required=True)
    args = parser.parse_args()
    root = args.reports
    subprocess.run([sys.executable, "-B", HERE.parent / "g1/check.py",
                    "--reports", root, "--require-current"], check=True)
    for arch, machine in (("amd64", "x86_64"), ("arm64", "aarch64")):
        candidate = read_report(root / f"{arch}.q.json")["gates"][arch]["native"]["artifact"]["sha256"]
        verify_scale(read_report(root / f"{arch}.scale.json"), machine)
        verify_live(root / f"{arch}.endurance.json", machine, candidate)
    print("PASS C10 and C11 paired native acceptance")


if __name__ == "__main__":
    main()
