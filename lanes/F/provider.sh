#!/bin/bash
set -euo pipefail
work=${1:?supply staging directory}
mkdir -p "$work/vendor/lib"
case $(uname -m) in
    aarch64) arch=arm64 ;;
    x86_64) arch=amd64 ;;
    *) exit 2 ;;
esac
log=$(realpath "$(dirname "$0")/../../g0/evidence/$arch.log")
# Only accept the native G0 archives. An explicit path must match.
verify() {
    local name hash
    for name in ssl crypto; do
        hash=$(awk -v lib="vendor/lib/libs1$name.a" '$2==lib {print $1}' "$log")
        [[ $hash =~ ^[a-f0-9]{64}$ ]] || return 1
        (cd "$1" && echo "$hash  lib$name.a" | sha256sum -c -) || return 1
    done
}
if [[ -z ${OPENSSL_DIR:-} ]]; then
    for dir in "$HOME"/.cache/bloodkube-g0.*; do
        if [[ -d $dir/include/openssl ]] && verify "$dir" >/dev/null 2>&1; then
            OPENSSL_DIR=$dir
            break
        fi
    done
fi
if [[ -n ${OPENSSL_DIR:-} ]]; then
    verify "$OPENSSL_DIR"
    for name in ssl crypto; do cp "$OPENSSL_DIR/lib$name.a" "$work/vendor/lib/libfh$name.a"; done
    cp -R "$OPENSSL_DIR/include" "$work/vendor/"
else
    mkdir -p "$work/vendor/include"
    headers=/usr/include/openssl-3/openssl
    if [[ ! -d "$headers" ]]; then headers=/usr/include/openssl; fi
    cp -R "$headers" "$work/vendor/include/"
    for name in ssl crypto; do cp "/usr/lib/lib$name.so.3" "$work/vendor/lib/libfh$name.so"; done
fi
