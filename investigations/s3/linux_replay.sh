#!/bin/bash
# Offline Mac cross-build and replay in the existing OrbStack Linux VM.
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
source linux_build.sh

for arch in arm64 amd64; do
    build_worker "$arch"
    # Stream only the executable, runner and frozen oracles. No host mounts.
    COPYFILE_DISABLE=1 tar --no-xattrs -cf - crash_replay.py s4.json golden/trace.json -C "$work/$arch" worker worker.sha256 |
        "${guest[@]}" -i "$image" -ec '
            set -eu
            export TMPDIR=/tmp
            cd "$(mktemp -d)"
            tar xf -
            uname -smr
            id
            python3 --version
            stat -f -c "journal filesystem %T" "$TMPDIR"
            test "$(stat -f -c %T "$TMPDIR")" = overlayfs
            test "$(id -u)" = 65534
            cat worker.sha256
            sha256sum -c worker.sha256
            python3 -IB crash_replay.py --worker ./worker
        '
done
