#!/bin/bash
# Test the operational tooling against the combined binary.
# usage: lanes/F/ops/run.sh [BINARY]   Without BINARY, build one offline.
set -euo pipefail
if (( $# > 1 )); then echo "usage: $0 [BINARY]" >&2; exit 64; fi
binary=
if [[ -n ${1:-} ]]; then binary=$(realpath -e "$1"); fi
cd "$(dirname "$0")/../../.."
if [[ -z $binary ]]; then
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    export BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
    integration/stage.sh "$work"
    (cd "$work" && blood build --offline --opt 1 -o bloodkube)
    binary=$work/bloodkube
fi
sha256sum "$binary"
BK_BINARY=$binary python3 -B lanes/F/ops/test_ops.py
python3 -B lanes/F/ops/test_live.py "$binary"
