#!/bin/bash
set -eu
cd "$(dirname "$0")"
empty=$(mktemp "$PWD/.blood/empty.XXXXXX")
trap 'rm -f "$empty"' EXIT
chmod 444 "$empty"
docker run --security-opt no-new-privileges --security-opt "seccomp=$PWD/fixture-seccomp.json" --platform linux/arm64 --pull never --rm --network none --read-only \
  --cap-drop ALL --user 65534:65534 --tmpfs /tmp:rw,exec,nosuid,nodev,mode=1777 \
  -v "$empty:/etc/ld.so.cache:ro" \
  -v "$PWD/.blood/work/arm64-host:/host:ro" -v "$PWD/probe.py:/probe.py:ro" \
  -v "$PWD/trace.sh:/trace.sh:ro" --entrypoint /bin/sh \
  sha256:36902134ec441b84531f92a48916cde6c2c1bb1d532326837b858906d8659a8b /trace.sh /host --manifest "$(awk '{print $2}' .blood/work/arm64.oci)"
