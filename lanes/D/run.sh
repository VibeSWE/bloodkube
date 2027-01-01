#!/bin/sh
set -eu
export PYTHONOPTIMIZE=0
output=
if [ "$#" -gt 0 ]; then
    [ "$#" -eq 2 ] && [ "$1" = --output ] || exit 2
    output=$(realpath -m -- "$2")
    test ! -e "$output"
fi
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp roundtrip.py workload.py workload.c oci.c oci.h stream.c stream.h retention.py pressure.py multi.py recovery.py package.blood main.blood runtime.blood network.blood manager.blood peer.c native.c manager.c ../../investigations/s2/pack.py ../../investigations/s2/probe.S "$tmp/"
sed 's/^namespace bloodkube$/namespace bkd/' ../../s3_v0.blood > "$tmp/contracts.blood"
cp ../../investigations/s3/inputs/attempt.json "$tmp/input.json"
cp ../../investigations/s3/golden/attempt.json "$tmp/golden.json"
cd "$tmp"
python3 pack.py
blood load .
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
blood build --offline --opt 1 -o worker
python3 -c 'from pathlib import Path; assert Path("image.tar").read_bytes() in Path("worker").read_bytes()'
mkdir state
cp worker input.json golden.json state/
cd state
python3 - <<'EXTRA'
import json
from pathlib import Path
p = Path("input.json")
events = json.loads(p.read_text())
events.append(dict(op="assign", uid="u2", attempt=1, node="n1", revision=4))
p.write_text(json.dumps(events))
EXTRA
# Fixture for interrupted preparation with no live owner.
mkdir -p root/data
echo incomplete > pending
echo abandoned > root/uid
./worker --interrupt-worker > results
cat results
test "$(./worker logs u2/1)" = ABC
test "$(./worker logs u1/1)" = stale
test "$(./worker logs u1/1 1)" = ABC
test "$(./worker logs u2/1 1)" = stale
test "$(./worker resume u1/2)" = stale
python3 - <<'PY'
import json
from pathlib import Path

results = [json.loads(line) for line in Path("results").read_text().splitlines()]
assert results[:-1] == json.loads(Path("golden.json").read_text())["results"]
assert results[-1] == dict(code="ok", value="u2/1", effect="start u2/1", retry="none")
assert not Path("root").exists() and not Path("pending").exists()
assert Path("claim/marker").read_bytes() == b"u1"
assert next(Path().glob("sha256:*")).read_bytes() == Path("../image.tar").read_bytes()
history = [json.loads(p.read_text()) for p in Path().glob("exit-*")]
assert len(history) == 3
assert {(r["active"]["uid"], r["active"]["attempt"]) for r in history} == {("u1", 1), ("u1", 2), ("u2", 1)}
assert all(r["logs"] == "ABC" and r["status"] == 37 for r in history)
assert json.loads(Path("journal").read_text()) in history
print("v0 golden matched, 3 exits, marker retained, sandbox collected")
PY
cd ..
python3 recovery.py
python3 retention.py
python3 multi.py
python3 roundtrip.py
python3 workload.py
if [ -n "$output" ]; then
    # Never replace an existing binary, even if created during verification.
    python3 - "$output" <<'PY'
from pathlib import Path
import shutil
import sys

with open("worker", "rb") as src, open(sys.argv[1], "xb") as dst:
    shutil.copyfileobj(src, dst)
Path(sys.argv[1]).chmod(0o700)
PY
fi
