#!/bin/bash
# Run the upstream packer against the target's own cc. Only build inputs
# enter the container. Its stdout is reserved for the generated tar stream.
set -euo pipefail
cd "$(dirname "$0")"
source ./images.sh
if [[ $3 = cross ]]; then
  docker run --platform "linux/$1" --pull never --rm --network none --read-only \
    --cap-drop ALL --user 65534:65534 --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
    -v "$PWD/../s2:/src:ro" --entrypoint /bin/sh "$image" -ec '
      cd /tmp
      cp /src/pack.py /src/probe.S .
      python3 pack.py > digests
      mv image.tar first.tar
      python3 pack.py > /dev/null
      cmp first.tar image.tar
      tar cf - image.h image.tar digests
    ' | tar xf - -C "$2"
else
  cp ../s2/{pack.py,probe.S} "$2/"
  (cd "$2"; python3 pack.py > digests; mv image.tar first.tar
   python3 pack.py >/dev/null; cmp first.tar image.tar)
fi
grep "^linux/$1 " "$2/digests"
