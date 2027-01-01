#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
blood=${BLOOD:-$HOME/.blood/bin/blood}
"$blood" --version | grep -F 'blood 0.0.28 (#43475fb3, store vintage #b6a0044a)'
export BLOOD_CPU=generic BLOOD_OFFLINE=1
case "$1" in
 arm64) triple=aarch64-unknown-linux-gnu ;;
 amd64) triple=x86_64-unknown-linux-gnu ;;
 darwin) triple=arm64-apple-darwin ;;
 *) exit 2 ;;
esac
mkdir -p .blood/work
work="$PWD/.blood/work"
pkg=$(mktemp -d "$work/pkg.XXXXXX")
trap 'rm -rf "$pkg"' EXIT
cp *.blood "$pkg/"
cp bridge.c owner.c "$pkg/"
python3 stage.py "$pkg"
if [[ $1 != darwin ]]; then
  mode=native
  if [[ $# = 2 ]]; then mode=cross; fi
  ./pack.sh "$1" "$pkg" "$mode"
fi
mkdir -p "$pkg/vendor/lib"
if [[ $# = 2 ]]; then
  SYSROOT=$(cd "$2" && pwd)
  export SYSROOT
  lib="$SYSROOT/usr/lib/${triple/-unknown/}"
  export BLOOD_CC="$pkg/clang"
  cat > "$BLOOD_CC" <<'WRAPPER'
#!/bin/sh
exec /opt/homebrew/opt/llvm/bin/clang --sysroot="$SYSROOT" "$@"
WRAPPER
  chmod +x "$BLOOD_CC"
else
  lib=${LIBDIR:-/usr/lib/${triple/-unknown/}}
  if [[ $1 = darwin ]]; then
    prefix=/opt/homebrew/opt/openssl@3.5
    lib=$prefix/lib
    cp -R "$prefix/include" "$pkg/vendor/"
  fi
fi
if [[ $1 = arm64 ]]; then
  sed 's/"s1crypto"/"s1crypto", "s1z", "s1zstd"/' package.blood > "$pkg/package.blood"
  for name in z zstd; do cp "$lib/lib$name.a" "$pkg/vendor/lib/libs1$name.a"; done
fi
for name in ssl crypto; do cp "$lib/lib$name.a" "$pkg/vendor/lib/libs1$name.a"; done
cd "$pkg"
"$blood" check
if [[ $# = 1 ]]; then
  "$blood" test
fi
"$blood" build sone.main --offline --target "$triple" -o "$work/$1-host"
if [[ $1 != darwin ]]; then
  python3 - "$work/$1-host" <<'VERIFY'
from pathlib import Path
import sys
image = Path("image.tar").read_bytes()
if Path(sys.argv[1]).read_bytes().count(image) != 1:
    raise SystemExit("expected one embedded OCI layout")
VERIFY
  cp digests "$work/$1.oci"
fi
file "$work/$1-host"
if command -v sha256sum >/dev/null; then
  sha256sum "$work/$1-host" vendor/lib/*.a
else
  shasum -a 256 "$work/$1-host" vendor/lib/*.a
fi
