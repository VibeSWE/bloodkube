#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
stage=${1:?supply an empty staging directory}
sh lanes/A/stage.sh "$stage"
sha256sum -c lanes/B/pins
python3 lanes/B/generate.py --schema-only > "$stage/schema.blood"
for src in lanes/B/{api,proto,wire,packaged}.blood.in integration/b/*.blood.in; do
    cp "$src" "$stage/$(basename "$src" .in)"
done
cp lanes/C/control.blood "$stage/"
cp lanes/C/projection.blood "$stage/control_projection.blood"
cp integration/c/reconcile.blood.in "$stage/reconcile.blood"
cp lanes/E/{*.blood,*.c,live.py} "$stage/"
cp lanes/E/node.blood.in "$stage/node.blood"
cp integration/ae/replay.py "$stage/"
cp lanes/F/{host.blood,host.c,tls.c} "$stage/"
cp integration/b/http.c "$stage/"
lanes/F/provider.sh "$stage"
cp integration/main.blood.in "$stage/main.blood"
cp lanes/D/{runtime.blood,network.blood,manager.blood,manager.c,native.c,peer.c} "$stage/"
sed 's/^namespace bloodkube$/namespace bkd/' s3_v0.blood > "$stage/contracts.blood"
cp investigations/s3/inputs/attempt.json "$stage/input.json"
cp investigations/s3/golden/attempt.json "$stage/golden.json"
cp investigations/s2/pack.py integration/de/probe.c "$stage/"
(
    cd "$stage"
    cc -Wall -Wextra -Werror -O1 -static -no-pie -s -Wl,--build-id=none,-z,noexecstack probe.c -o probe
    python3 -B pack.py --prebuilt
    rm probe
)
mkdir -p "$stage/investigations/s3"
cp -r investigations/s3/{inputs,golden} "$stage/investigations/s3/"
cat > "$stage/package.blood" <<'PKG'
Package {
    name: "bloodkube"
    entry: "bloodkube.main"
    version: "0.1.0"
    ffi: Ffi {
        symbols: ["fh_*", "bk_a_*", "bkd_*", "e_node", "e_link", "e_dns", "e_service", "e_forward", "e_next", "e_answer"]
        linux: Link {
            include_dirs: ["vendor/include"]
            lib_dirs: ["vendor/lib"]
            libs: ["fhssl", "fhcrypto"]
            c_sources: ["host.c", "tls.c", "http.c", "io.c", "native.c", "manager.c", "peer.c", "link.c", "socket.c"] }
    }
}
PKG
