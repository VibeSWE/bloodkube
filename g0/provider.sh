set -euo pipefail
umask 077
out=$(mktemp -d "$HOME/.cache/bloodkube-g0.XXXXXXXX")
echo "$out"
src=( "$HOME"/.cargo/registry/src/*/openssl-src-300.5.4+3.5.4/openssl )
cd "$out"
cp -r "${src[0]}"/* .
case $(uname -m) in aarch64) target=linux-aarch64; jobs=3;; x86_64) target=linux-x86_64; jobs=6;; esac
perl Configure "$target" no-shared no-tests no-module no-legacy no-engine no-dso --prefix="$out/prefix" >build.log 2>&1
nice -n 12 make -j"$jobs" build_libs >>build.log 2>&1 || { tail -18 build.log; exit 1; }
sha256sum libssl.a libcrypto.a
