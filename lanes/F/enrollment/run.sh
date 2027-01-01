#!/bin/bash
# Build standalone F in a temporary directory and test enrollment against it.
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export BLOOD_CPU=generic BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
cp ../*.blood ../*.c "$work/"
../provider.sh "$work"
(cd "$work" && blood build fhost.main --offline --opt 1 -o "$work/bk")
# Exercise F's credential loader for admin, which the standalone CLI omits.
cat > "$work/loader.c" <<'C'
#include <stdlib.h>
#include <string.h>
int fh_credentials(int, const char *, size_t, const char *, size_t);
int main(int c, char **v) {
    return c != 4 || fh_credentials(atoi(v[1]), v[2], strlen(v[2]), v[3], strlen(v[3])) != 1;
}
C
cc -I"$work/vendor/include" "$work/loader.c" ../tls.c -L"$work/vendor/lib" \
    -Wl,-rpath,"$work/vendor/lib" -lfhssl -lfhcrypto -ldl -lpthread -o "$work/loader"
(cd "$work" && sha256sum bk loader)
BK=$work/bk BK_LOADER=$work/loader python3 test_enroll.py -v
