#!/bin/sh
set -eu
case "${1:-}" in
    --lifetime-only) unset S2_TEST_LEAF ;;
    "") ;;
    *) echo "usage: $0 [--lifetime-only]" >&2; exit 2 ;;
esac
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp package.blood main.blood native.c probe.S pack.py "$tmp/"
cd "$tmp"
python3 pack.py
mv image.tar first.tar
python3 pack.py
cmp first.tar image.tar
rm first.tar probe
blood load .
blood check
blood test -k s2
blood build --offline -o s2
python3 -c 'from pathlib import Path; assert Path("image.tar").read_bytes() in Path("s2").read_bytes()'
rm image.tar image.h
ldd ./s2
mkdir run
cd run
../s2
test ! -e root
cat snapshot
echo
if [ "${1:-}" != --lifetime-only ] && [ -z "${S2_TEST_LEAF:-}" ]; then
    exit 77
fi
