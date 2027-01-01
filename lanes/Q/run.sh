#!/bin/sh
set -eu
export PYTHONOPTIMIZE=0
cd "$(dirname "$0")/../.."
for tool in blood python3 readelf; do
  command -v "$tool" >/dev/null || { echo "missing $tool" >&2; exit 1; }
done
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
printf 'Package { name: "verification" }\n' > "$stage/package.blood"
cp lanes/Q/*.blood "$stage/"
(
  cd "$stage"
  blood check
  BLOOD_NO_VERDICT_CACHE=1 blood test --engine native
  blood build verification.main --offline --dev -o "$stage/model"
) >&2
python3 -B lanes/Q/verify.py "$stage/model" "$@"
