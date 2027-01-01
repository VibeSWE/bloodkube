#!/bin/bash
# Source can be a local read-only checkout or an archive streamed from the
# pinned checkout on the verification host. Never build in either checkout.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
rev=18df8e682d66eecf986fc8a2c6e5481697f0b80d
lab=examples/bloodkube-s4
adapter=examples/journal
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export PATH="$HOME/.blood/toolchains/v0.0.28:$PATH"
export BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
replay=${S3_EDGE_REPLAY:-}
unset S4_REPLAY S3_EDGE_REPLAY S3_EDGE_SHARD
uname -smr
blood --version | grep -F 'blood 0.0.28 ('
if [[ $1 == --remote ]]; then
    ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$2" \
        "git -C ~/Projects/blood-dst archive $rev package.blood src $lab" > "$tmp/source.tar"
else
    git -C "$1" archive "$rev" package.blood src "$lab" > "$tmp/source.tar"
fi
cd "$tmp"
tar xf source.tar
cmp "$lab/traces.json" "$here/../s4.json"
echo "blood-dst $rev, upstream traces byte-identical"
mkdir -p "$adapter/src"
cp "$root"/s3_{v0,journal,store,cursor}.blood "$adapter/src/"
cp "$here/package.blood.in" "$adapter/package.blood"
cp "$here/journal.blood.in" "$adapter/src/journal.blood"
cp "$here/journal_tests.blood.in" "$adapter/src/journal_tests.blood"
cp "$here/edges.blood.in" "$adapter/src/edges.blood"
cp "$here/edges_tests.blood.in" "$adapter/src/edges_tests.blood"
echo 'Workspace { members: [".", "examples/bloodkube-s4", "examples/journal"] }' > workspace.blood
blood check --all-errors
blood build "$lab" --dev --offline -o "$tmp/model"
blood build "$adapter" --dev --offline -o "$tmp/journal"
(cd "$adapter" && blood build bloodkube.edge.main --dev --offline -o "$tmp/edges")
if [[ -n $replay ]]; then
    S3_EDGE_REPLAY="$replay" "$tmp/edges"
    exit 0
fi
python3 -B "$lab/compare.py" "$tmp/model"
python3 -B "$here/compare.py" "$tmp/model" "$tmp/journal"
python3 -B "$here/edges.py" "$tmp/edges"
blood test "$lab" --engine native
blood test "$adapter" --engine native
