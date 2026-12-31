#!/bin/sh
# On an offline Linux host, trace the harness and split out the target processes.
set -eu
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
host=$(realpath "$1")
strace -ff -s 200 -e trace=%file,%network,%process,fsync,fdatasync,close \
  -o "$dir/log" python3 -I "$(dirname "$0")/probe.py" "$host"
count=0
for file in "$dir"/log.*; do
  if grep -Fq "execve(\"$host\"" "$file"; then
    count=$((count+1))
    sed -n '/^execve(/,$p' "$file"
  fi
done
test "$count" -eq 9
