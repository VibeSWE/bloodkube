#!/usr/bin/env bash
set -euo pipefail
d=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
test "${d##*/}" = driver
echo +pids > "${d%/*}/cgroup.subtree_control"
export S2_TEST_LEAF="${d%/*}/probe"
mkdir "$S2_TEST_LEAF"
trap 'rmdir "$S2_TEST_LEAF"' EXIT
echo 1 > "$S2_TEST_LEAF/pids.max"
# Prove the controller enforces the ceiling before putting the real probe here.
python3 - <<'CHECK'
import errno, os
from pathlib import Path
leaf = Path(os.environ["S2_TEST_LEAF"])
def denials():
    return int(dict(row.split() for row in (leaf/"pids.events").read_text().splitlines())["max"])
before = denials()
(leaf/"cgroup.procs").write_text(str(os.getpid()))
try:
    pid = os.fork()
except OSError as error:
    if error.errno != errno.EAGAIN or denials() != before + 1:
        raise
else:
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    raise RuntimeError("PID controller let a second process through")
print("PASS second process denied, EAGAIN and pids.events increment")
CHECK
python3 -u "$1" "$2"
test "$(cat "$S2_TEST_LEAF/pids.current")" = 0
echo "PASS empty leaf after exit"
