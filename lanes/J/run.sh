#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export BLOOD_CPU=generic BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
./stage.sh "$work"
(
    cd "$work"
    blood check
    blood test
    blood build enroll.main --offline --opt 1 -o "$work/bk"
)
if [[ ${1:-} == --portable ]]; then exit 0; fi
for cmd in unshare ip openssl python3; do
    command -v "$cmd" >/dev/null || { echo "missing $cmd" >&2; exit 1; }
done
unshare -Urn bash -ec '
    ip link set lo up
    ip addr add 192.0.2.1/32 dev lo
    ip addr add 192.0.2.2/32 dev lo
    python3 -B live.py "$1"
' bash "$work/bk"
