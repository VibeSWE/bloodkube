#!/bin/bash
set -euo pipefail
export BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONOPTIMIZE=0
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
sh lanes/A/stage.sh "$work"
cc -Wall -Wextra -Werror -static -Os lanes/A/power/init.c -o "$work/init"
python3 lanes/A/power/test.py "$work" "${KERNEL:-/usr/lib/modules/7.2.11-arch1-1/vmlinuz}"
