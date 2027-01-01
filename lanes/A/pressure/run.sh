#!/bin/sh
# Run from the repository root. Everything is written below one private temp dir.
set -eu
export BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONOPTIMIZE=0
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/stock" "$work/session"
sh lanes/A/stage.sh "$work/stock"
sh lanes/A/stage.sh "$work/session"
# Same provider sources. Only the disposable fixture driver keeps calling
# dispatch after a Fault, as a careless embedding caller might.
python3 - "$work/session/driver.blood" <<'PY'
import sys
from pathlib import Path
path = Path(sys.argv[1])
text = path.read_text()
old = "let r = dispatch(dir, fd, mut s, q)?\n"
assert text.count(old) == 1
path.write_text(text.replace(old, '''let r = dispatch(dir, fd, mut s, q) catch { _ => {
            std.sys.Stdio.write_out("\\"fault\\"\\n")?
            continue
        } }
'''))
PY
cc -Wall -Wextra -Werror -O1 -shared -fPIC lanes/A/pressure/fault.c -o "$work/fault.so" -ldl

# Each part owns a separate store directory, so parts can share the host.
start() {
    name=$1
    shift
    "$@" > "$work/$name.log" 2>&1 &
    jobs="$jobs $name:$!"
}
finish() {
    status=0
    for job in $jobs; do
        wait "${job#*:}" || { status=1; echo "FAILED: ${job%:*}"; }
        cat "$work/${job%:*}.log"
    done
    jobs=
    [ "$status" = 0 ] || exit 1
}
build() {
    cd "$work/$1"
    blood check
    blood build --offline --opt 1 -o provider
    echo "$1 $(sha256sum provider)"
}
jobs=
start build-stock build stock
start build-session build session
finish
for part in append rotation unavailable; do
    start "$part" python3 lanes/A/pressure/test.py "$work" "$part"
done
# A mapped user and mount namespace gives a size-capped tmpfs without host
# privilege. The mount disappears with the namespace.
start volume unshare --user --map-root-user --mount \
    python3 lanes/A/pressure/test.py "$work" volume
finish
echo "pressure: all parts passed"
