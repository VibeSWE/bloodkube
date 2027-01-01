#!/bin/bash
# Test the operational tooling against the combined binary.
# usage: lanes/F/ops/run.sh [BINARY]   Without BINARY, build one offline.
set -euo pipefail
if (( $# > 1 )); then echo "usage: $0 [BINARY]" >&2; exit 64; fi
binary=
if [[ -n ${1:-} ]]; then binary=$(realpath -e "$1"); fi
cd "$(dirname "$0")/../../.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
if [[ -z $binary ]]; then
    export BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
    mkdir "$work/stage"
    integration/stage.sh "$work/stage"
    (cd "$work/stage" && blood build --offline --opt 1 -o bloodkube)
    binary=$work/stage/bloodkube
fi
sha256sum "$binary"
export BK_BINARY=$binary

# The suites share nothing but the binary, so they run at the same time.
tests=lanes/F/ops
python3 -B $tests/test_ops.py >"$work/ops.log" 2>&1 & ops=$!
python3 -B $tests/test_storage.py Mounts >"$work/mounts.log" 2>&1 & mounts=$!
python3 -B $tests/test_storage.py Interrupted >"$work/interrupted.log" 2>&1 & interrupted=$!
python3 -B $tests/test_live.py "$binary" >"$work/live.log" 2>&1 & live=$!
failed=0
for suite in ops mounts interrupted live; do
    status=0
    wait "${!suite}" || status=$?
    echo "== $suite exit $status"
    cat "$work/$suite.log"
    if (( status )); then failed=1; fi
done
exit $failed
