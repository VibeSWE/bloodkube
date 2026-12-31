#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
out=${1:?empty staging directory}
mkdir -p "$out"
cp ../F/{tls.c,host.c,host.blood} binding.c *.blood "$out/"
../F/provider.sh "$out"
test -f "$out/vendor/lib/libfhssl.a" || { echo 'J needs the pinned native G0 OpenSSL archives' >&2; exit 1; }
