#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
provider=$(realpath "${1:?provide a native OpenSSL build directory}")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export BLOOD_CPU=generic BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
uname -srm
systemctl --version | head -1
blood --version
if ! command -v clang >/dev/null; then export PATH="$HOME/.blood/native-tools:$PATH"; fi
clang --version | head -1
export BLOOD_CACHE_DIR="$tmp/cache" BLOOD_RT_NOCACHE=1 BLOOD_OBJ_CACHE="$tmp/obj"
export G0_FLAGS="$tmp/flags" BLOOD_CC="$here/clang-safe"
cd "$here/.."
blood check
blood test
"$here/fixtures.sh"
mkdir -p "$tmp/pkg"
cp investigations/s1/{host.blood,package.blood,bridge.c,probe.py} "$tmp/pkg/"
cp investigations/s2/{main.blood,native.c,pack.py,probe.S} "$tmp/pkg/"
cd "$tmp/pkg"
patch -F0 -p1 < "$here/combine.patch"
mkdir -p vendor/lib
cp -R "$provider/include" vendor/
for name in ssl crypto; do cp "$provider/lib$name.a" "vendor/lib/libs1$name.a"; done
sha256sum vendor/lib/*.a
python3 pack.py
mv image.tar first.tar
python3 pack.py
cmp first.tar image.tar
rm first.tar probe
blood load .
blood check
blood test
for opt in 2 3; do
    echo "native offline --opt $opt"
    : > "$G0_FLAGS"
    blood build sone.main --offline --opt "$opt" -o host
    grep -q -- "-O$opt .*-fno-vectorize -fno-slp-vectorize" "$G0_FLAGS" || { cut -c1-180 "$G0_FLAGS"; exit 1; }
    echo "verified -O$opt -fno-vectorize -fno-slp-vectorize"
    sha256sum host
    readelf -V host | grep -oE 'GLIBC_[0-9.]+' | sort -Vu | tail -1
    readelf -d host > dynamic
    grep NEEDED dynamic
    if grep -E 'NEEDED.*lib(ssl|crypto)' dynamic; then exit 1; fi
    python3 -c 'from pathlib import Path; assert Path("image.tar").read_bytes() in Path("host").read_bytes()'
    systemd-run --user --quiet --wait --pipe -p Delegate=pids -p DelegateSubgroup=driver \
        bash "$here/leaf.sh" "$tmp/pkg/probe.py" "$tmp/pkg/host"
done
