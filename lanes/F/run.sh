#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export BLOOD_CPU=generic BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
cp *.blood *.c "$work/"
mkdir -p "$work/vendor/lib"
if [[ -n ${OPENSSL_DIR:-} ]]; then
  # Recorded fixture inputs for this native arm64 run. Other builds need their own pins.
  (cd "$OPENSSL_DIR" && sha256sum -c - <<'EOF'
5dc77e6ca43bcb57c7a6f5a75ea6d41d90081a4554198a64953540b7e7ebd41c  libcrypto.a
5c65ddf3d4cf1146b16e386f7406b7f4b00c6bd8673b5b6c53f5db74d29e287c  libssl.a
EOF
  )
  cp -R "$OPENSSL_DIR/include" "$work/vendor/"
  for name in ssl crypto; do cp "$OPENSSL_DIR/lib$name.a" "$work/vendor/lib/libfh$name.a"; done
else
  cp -R /usr/include/openssl-3 "$work/vendor/include"
  for name in ssl crypto; do cp "/usr/lib/lib$name.so.3" "$work/vendor/lib/libfh$name.so"; done
fi
(
  cd "$work"
  blood --version
  blood check
  blood test
  blood build fhost.main --offline -o "$work/bk"
  readelf -d bk | grep NEEDED
  if [[ -n ${OPENSSL_DIR:-} ]] && readelf -d bk | grep -E 'NEEDED.*lib(ssl|crypto)'; then exit 1; fi
)
python3 -B test.py "$work/bk"
