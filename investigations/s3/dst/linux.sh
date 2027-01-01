#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../../.."
host=${1:?supply authorized user@host with the pinned Blood DST checkout}
COPYFILE_DISABLE=1 tar --no-xattrs -cf - s3_{v0,journal,store,cursor}.blood \
    investigations/s3/{crash_replay.py,s4.json,golden/trace.json,dst/*.in,dst/*.py,dst/run.sh} |
    ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$host" '
        set -eu
        umask 077
        work=$(mktemp -d "$HOME/.s3-dst.XXXXXXXX")
        trap '\''rm -rf "$work"'\'' EXIT
        cd "$work"
        tar xf -
        export TMPDIR="$work"
        bash investigations/s3/dst/run.sh "$HOME/Projects/blood-dst"
    '
