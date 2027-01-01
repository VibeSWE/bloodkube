#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
work=$1
source linux_build.sh
build_worker arm64
/opt/homebrew/opt/llvm/bin/llvm-readelf -d "$work/arm64/worker" | grep NEEDED
"${guest[@]}" -i "$image" -ec '
    cd /tmp
    gcc -static -Os -Wall -Werror -x c -o init -
    cat init
' < vm/init.c > "$work/init"
ubuntu=sha256:4181b7ff10c6de0ac360abd22cd557c4f5a635db4f7e4ab52a95f118f2b33546
"${guest[@]}" "$ubuntu" -ec '
    cd /tmp
    truncate -s 32M disk
    /sbin/mke2fs -q -t ext4 -F -E lazy_itable_init=0,lazy_journal_init=0 disk
    cat disk
' > "$work/blank.raw"
swiftc vm/PowerCut.swift -o "$work/vz"
cat > "$work/entitlements.plist" <<'PLIST'
<plist version="1.0"><dict><key>com.apple.security.virtualization</key><true/></dict></plist>
PLIST
codesign --force --sign - --entitlements "$work/entitlements.plist" "$work/vz"
mkdir -p "$work/root"/{lib,dev,proc,tmp,data}
cp "$work/init" "$work/arm64/worker" "$work/root/"
chmod 755 "$work/root/init" "$work/root/worker"
cp -L "$SYSROOT/usr/lib/aarch64-linux-gnu/"{ld-linux-aarch64.so.1,libc.so.6} "$work/root/lib/"
COPYFILE_DISABLE=1 tar --no-xattrs -C "$work/root" -cf - . |
    "${guest[@]}" -i "$ubuntu" -ec '
        cd /tmp
        mkdir files
        tar -C files -xf -
        truncate -s 32M root
        /sbin/mke2fs -q -t ext4 -F -d files root
        cat root
    ' > "$work/root.raw"
