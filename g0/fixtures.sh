#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
rev=77df699cc8fa13cb435c035fc19dd1678015bed1
ir=apigen/ir/v1.37.3
path="$tmp/.local/share/bloodkube/inputs/$rev/$ir"
mkdir -p "$path"
for f in apps_v1 core_v1 discovery_v1 meta_v1; do
    git -C "${RUSTKUBE:-$HOME/Projects/rustkube}" show "$rev:$ir/$f.json" > "$path/$f.json"
done
echo "RustKube $rev"
(cd investigations/s3 && python3 -B extract.py "$path" | cmp - schema.json && HOME="$tmp" python3 -B check.py)
rev=18df8e682d66eecf986fc8a2c6e5481697f0b80d
if [[ -n "${DST_ARCHIVE:-}" ]]; then
    cp "$DST_ARCHIVE" "$tmp/s4.tar"
else
    git -C "${BLOOD_DST:-$HOME/Projects/blood-dst}" archive "$rev" > "$tmp/s4.tar"
fi
test "$(git get-tar-commit-id < "$tmp/s4.tar")" = "$rev"
echo "Blood DST $rev"
tar -C "$tmp" -xf "$tmp/s4.tar"
lab="$tmp/examples/bloodkube-s4"
cmp "$lab/traces.json" investigations/s4/traces.json
for opt in 2 3; do
    echo "S4 replay --opt $opt"
    : > "$G0_FLAGS"
    sed "s/ --dev / --opt $opt /" "$lab/run.sh" > "$lab/optimized.sh"
    sh "$lab/optimized.sh"
    grep -q -- "-O$opt .*-fno-vectorize -fno-slp-vectorize" "$G0_FLAGS"
    echo "S4 verified -O$opt -fno-vectorize -fno-slp-vectorize"
done
