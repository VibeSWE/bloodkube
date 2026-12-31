#!/bin/sh
set -eu
export BLOOD_OFFLINE=1
export PYTHONOPTIMIZE=0
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
sh lanes/A/stage.sh "$stage"
(
    cd "$stage"
    blood check
    BLOOD_NO_VERDICT_CACHE=1 blood test
    blood build --offline --opt 1 -o provider
)
python3 lanes/A/matrix.py "$stage"
if [ "${CROSS_ARM64:-0}" = 1 ]; then
    export BLOOD_CC="$PWD/lanes/A/zig-cc"
    (
        cd "$stage"
        blood build --offline --target aarch64-unknown-linux-gnu -o provider-arm64
        file provider provider-arm64
    )
fi
