#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
stage=${1:?supply an empty staging directory}
sh lanes/A/stage.sh "$stage"
cp lanes/E/{*.blood,*.c,live.py} "$stage/"
cp lanes/E/node.blood.in "$stage/node.blood"
cp integration/ae/replay.py "$stage/"
cp integration/ae/main.blood.in "$stage/main.blood"
mkdir -p "$stage/investigations/s3"
cp -r investigations/s3/{inputs,golden} "$stage/investigations/s3/"
cat > "$stage/package.blood" <<'PKG'
Package {
    name: "bloodkube"
    entry: "bloodkube.main"
    version: "0.1.0"
    ffi: Ffi {
        symbols: ["bk_a_*", "e_node", "e_link", "e_dns", "e_service", "e_forward", "e_next", "e_answer"]
        linux: Link { c_sources: ["io.c", "link.c", "socket.c"] }
    }
}
PKG
