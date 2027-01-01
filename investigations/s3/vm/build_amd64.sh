#!/bin/bash
# Build the offline guest payload on the Mac. No kernel or host files bundled.
set -euo pipefail
cd "$(dirname "$0")/.."
dest=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
source linux_build.sh
build_worker amd64
mkdir "$dest"
"${guest[@]}" -i "$image" -ec '
    cd /tmp
    gcc -DS4_INITRAMFS -static -Os -Wall -Werror -x c -o init -
    cat init
' < vm/init.c > "$dest/init"
cp "$work/amd64/worker" "$dest/"
cp -L "$SYSROOT/usr/lib/x86_64-linux-gnu/"{ld-linux-x86-64.so.2,libc.so.6} "$dest/"
chmod 755 "$dest"/{worker,init}
cp crash_replay.py vm_replay.py kvm_replay.py s4.json "$dest/"
mkdir "$dest/golden"
cp golden/trace.json "$dest/golden/"
(cd "$dest" && shasum -a 256 worker init libc.so.6 ld-linux-x86-64.so.2)
