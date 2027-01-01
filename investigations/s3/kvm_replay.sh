#!/bin/bash
# Stage only the offline test payload. Both sides remove their own scratch data.
set -euo pipefail
cd "$(dirname "$0")"
host=${1:?supply user@host for an authorized native x86_64 KVM machine}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
bash vm/build_amd64.sh "$work/payload"
COPYFILE_DISABLE=1 tar --no-xattrs -cf - -C "$work/payload" . |
    ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -- "$host" '
        set -eu
        umask 077
        work=$(mktemp -d "$HOME/.s3-kvm.XXXXXXXX")
        trap '\''rm -rf "$work"'\'' EXIT
        cd "$work"
        tar xf -
        python3 -B -u kvm_replay.py
    '
