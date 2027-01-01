#!/bin/sh
set -eu
output=
if [ "$#" -gt 0 ]; then
    [ "$#" -eq 2 ] && [ "$1" = --output ] || exit 2
    output=$(realpath -m -- "$2")
    test ! -e "$output"
fi
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp roundtrip.py workload.py workload.c oci.c oci.h stream.c stream.h retention.py pressure.py multi.py recovery.py package.blood main.blood manager.blood native.c manager.c ../../investigations/s2/pack.py ../../investigations/s2/probe.S "$tmp/"
sed 's/^namespace bloodkube$/namespace bkd/' ../../s3_v0.blood > "$tmp/contracts.blood"
cp ../../investigations/s3/inputs/attempt.json "$tmp/input.json"
cp ../../investigations/s3/golden/attempt.json "$tmp/golden.json"
cd "$tmp"
python3 pack.py
blood load .
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
blood build --offline -o worker
python3 -c 'from pathlib import Path; assert Path("image.tar").read_bytes() in Path("worker").read_bytes()'
mkdir state
cp worker input.json golden.json state/
cd state
# Fixture for interrupted preparation with no live owner.
mkdir -p root/data
echo incomplete > pending
echo abandoned > root/uid
./worker > results
cat results
test "$(./worker logs u2/1)" = ABC
test "$(./worker logs u1/1)" = stale
test "$(./worker logs u1/1 1)" = ABC
test "$(./worker logs u2/1 1)" = stale
test "$(./worker resume u1/2)" = stale
python3 - <<'PY'
import json
from pathlib import Path

assert [json.loads(line) for line in Path("results").read_text().splitlines()] == json.loads(Path("golden.json").read_text())["results"]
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
