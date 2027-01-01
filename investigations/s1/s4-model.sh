#!/bin/sh
# Run the original DST lab without modifying its checkout or workspace.
set -eu
test "$(uname -sm)" = "Linux x86_64"
rev=18df8e682d66eecf986fc8a2c6e5481697f0b80d
lab=examples/bloodkube-s4
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git -C "$1" archive "$rev" "$lab" package.blood src > "$tmp/src.tar"
tar xf "$tmp/src.tar" -C "$tmp"
cmp "$(dirname "$0")/../s3/s4.json" "$tmp/$lab/traces.json"
export BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
echo "blood-dst $rev, traces.json identical to S3 s4.json"
blood --version
"$tmp/$lab/run.sh"
