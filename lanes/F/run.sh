#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export BLOOD_CPU=generic BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
cp *.blood *.c "$work/"
./provider.sh "$work"
(
  cd "$work"
  blood --version
  blood check
  blood test
  blood build fhost.main --offline --opt 1 -o "$work/bk"
  readelf -d bk | grep NEEDED
  if [[ -n ${OPENSSL_DIR:-} ]] && readelf -d bk | grep -E 'NEEDED.*lib(ssl|crypto)'; then exit 1; fi
)
python3 -B test.py "$work/bk"
