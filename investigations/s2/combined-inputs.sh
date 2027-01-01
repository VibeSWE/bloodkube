#!/bin/bash
# Stream only source inputs. Each native host supplies its own static archives.
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
rev=2136dee7b1ac3284e4b696cd826f9e2032b9777a
git -C ../.. archive "$rev" g0/{combine.patch,clang-safe} \
    investigations/s1/{host.blood,package.blood,bridge.c,probe.py} | tar -C "$tmp" -xf -
cp -R resilience vm.sh main.blood native.c probe.S pack.py "$tmp/"
tar -C "$tmp" -cf - .
