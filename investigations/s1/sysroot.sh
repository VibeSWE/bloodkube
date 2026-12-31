#!/bin/bash
# Extract only the local development inputs into a fresh scratch directory.
set -euo pipefail
source "$(dirname "$0")/images.sh"
mkdir -p "$(dirname "$2")"
mkdir "$2"
docker run --pull never --rm --network none --read-only --cap-drop ALL --user 65534:65534 \
  --platform "linux/$1" --entrypoint /bin/sh "$image" -ec '
    cd /
    t=$(gcc -dumpmachine)
    dpkg-query -W libc6-dev libssl-dev >&2
    cd usr/lib/$t
    set -- *.o libc.* libc_nonshared.* libm.* libmvec.* libpthread.* libdl.* librt.* \
      libgcc_s.* libssl.a libcrypto.a ld-linux*.so.*
    if [ "$t" = aarch64-linux-gnu ]; then
      dpkg-query -W zlib1g-dev libzstd-dev >&2
      set -- "$@" libz.a libzstd.a
    fi
    cd /
    {
      echo usr/include
      echo usr/lib/gcc/$t
      if [ -d usr/lib/linux/uapi ]; then echo usr/lib/linux/uapi; fi
      for f do echo "usr/lib/$t/$f"; done
    } | tar cf - -T -
  ' | tar xf - -C "$2"
cd "$2"
ln -s usr/lib lib
if [[ $1 = amd64 ]]; then
  mkdir lib64
  ln -s ../usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 lib64/
else
  ln -s aarch64-linux-gnu/ld-linux-aarch64.so.1 usr/lib/
fi
