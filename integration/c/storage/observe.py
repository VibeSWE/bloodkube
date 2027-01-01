"""Run the short workload with sync timing enabled and no armed delays."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
from types import SimpleNamespace

from scenario import HERE, Node, endurance, parse


def inner(base):
    # The observer is diagnostic only. Keep it out of release qualification.
    endurance.Node = lambda args, root: Node(args, root, base/"sync")
    endurance.inner(SimpleNamespace(
        profile="smoke", seed=11, duration=60, state=base/"node",
        binary=str(base/"bloodkube"), result=base/"result", progress=base/"events",
        host_net=sys.argv[3]))


def observe(base, binary):
    (base/"node").mkdir(mode=0o700)
    (base/"sync").mkdir()
    sp.run(["cc", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-o",
            base/"sync/delay.so", HERE/"delay.c", "-ldl"], check=True)
    exe = base/"bloodkube"
    shutil.copyfile(binary, exe)
    exe.chmod(0o500)
    with sp.Popen(["unshare", "-Urnpf", "--mount-proc", "--kill-child", sys.executable,
                   "-B", __file__, "--inner", str(base), os.readlink("/proc/self/ns/net")],
                  stdin=sp.PIPE) as child:
        try:
            if child.wait(timeout=180):
                raise RuntimeError("observer child failed")
        except sp.TimeoutExpired:
            child.kill()
            raise
    result = json.loads((base/"result").read_text())
    calls = parse((base/"sync/log").read_text())
    assert calls and not any(s.injected_ms for s in calls)
    groups = {}
    for call in calls:
        row = groups.setdefault(call.role, dict(completed=0, unfinished=0, errors=0, max_ms=0))
        if call.rc is None:
            row["unfinished"] += 1
            continue
        row["completed"] += 1
        row["errors"] += int(call.rc != 0)
        row["max_ms"] = max(row["max_ms"], round((call.end - call.start)*1000, 3))
    return dict(fixture="instrumented smoke, no injected delays", sha256=endurance.digest(exe),
                filesystem=endurance.filesystem(base), syncs=groups, result=result)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inner"]:
        inner(Path(sys.argv[2]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/tmp"))
    args = parser.parse_args()
    if not __debug__ or not os.geteuid():
        parser.error("run as an ordinary user with assertions enabled")
    with tempfile.TemporaryDirectory(dir=args.state_dir.resolve()) as work:
        report = observe(Path(work), args.binary)
    with args.report.open("x") as out:
        json.dump(report, out, indent=2)
        out.write("\n")
    if report["result"]["error"]:
        raise SystemExit(report["result"]["error"])
