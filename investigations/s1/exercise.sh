#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
source ./images.sh
empty=$(mktemp "$PWD/.blood/empty.XXXXXX")
trap 'rm -f "$empty"' EXIT
chmod 444 "$empty"
docker run --platform "linux/$1" --pull never --rm --network none --read-only \
  --cap-drop ALL --user 65534:65534 --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777 \
  -v "$empty:/etc/ld.so.cache:ro" \
  -v "$PWD/.blood/work/$1-host:/host:ro" -v "$PWD/probe.py:/probe.py:ro" \
  --entrypoint /usr/bin/python3 "$image" -I /probe.py /host
