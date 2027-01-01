"""Fixture for a real, bounded cgroup v2 group OOM in the multi-Pod test."""
import os
from pathlib import Path
import signal


def oom_kills(leaf):
    events = dict(line.split() for line in (leaf / "memory.events.local").read_text().splitlines())
    return int(events["oom_kill"])


def trigger_oom(leaf):
    # Only enter a disposable leaf belonging to the current test scope.
    assert leaf.parent.name.startswith("bkd-") and leaf.parent.name.endswith(".scope")
    assert leaf.name == "pod-ceiling"
    limit = int((leaf / "memory.max").read_text())
    assert limit == 64 * 1024 * 1024
    assert (leaf / "memory.oom.group").read_text().strip() == "1"
    assert str(os.getpid()) not in (leaf / "cgroup.procs").read_text().split()
    assert int((leaf / "memory.swap.max").read_text()) == 0
    before = oom_kills(leaf)
    pid = os.fork()
    if pid == 0:
        try:
            (leaf / "cgroup.procs").write_text("0")
            path = Path("/proc/self/cgroup").read_text().strip().split("::")[1]
            if Path("/sys/fs/cgroup" + path) != leaf:
                os._exit(2)
            # One allocation, bounded even if the kernel does not enforce the limit.
            data = bytearray(limit + 8 * 1024 * 1024)
            data[::4096] = b"x" * (len(data) // 4096)
        finally:
            os._exit(3)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == -signal.SIGKILL
    assert oom_kills(leaf) > before
