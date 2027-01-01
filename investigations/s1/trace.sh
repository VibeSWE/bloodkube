#!/bin/sh
# Trace every target launch and its descendants, excluding fixture setup.
set -eu
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
host=$(realpath "$1")
shift
strace -ff -s 200 -e trace=%file,%network,%process,fsync,fdatasync,close \
  -o "$dir/log" python3 -I "$(dirname "$0")/probe.py" "$host" --lifetime-only "$@"
python3 -I - "$dir" "$host" <<'PY'
from pathlib import Path
import re
import sys

directory, host = sys.argv[1:]
logs = {p.suffix[1:]: p.read_text() for p in Path(directory).glob("log.*")}
roots = [pid for pid, log in logs.items() if f'execve("{host}"' in log]
assert len(roots) == 10, roots
seen = set()
pending = roots.copy()
while pending:
    pid = pending.pop()
    assert pid not in seen
    seen.add(pid)
    log = logs[pid]
    if pid in roots:
        log = log[log.index('execve("'+host+'"'):]
    print("pid", pid)
    print(log, end="")
    pending.extend(re.findall(r"^(?:clone3?|v?fork)\(.*\)\s+= (\d+)$", log, re.M))
assert len(seen) == 15, seen
trace = "".join(logs[pid] for pid in seen)
execs = re.findall(r'^execve\("([^"]+)"', trace, re.M)
assert sorted(execs) == sorted([host]*10 + ["/proc/self/exe"]*5 + ["/probe"]), execs
assert "execveat(" not in trace
connections = re.findall(r"^connect\(.*", trace, re.M)
assert len(connections) == 3 and all("127.0.0.1" in c for c in connections)
assert re.findall(r"^(fsync|renameat)\(.*= 0$", trace, re.M) == ["fsync", "renameat", "fsync"]*6
PY
