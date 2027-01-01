#!/bin/sh
set -eu
for src in lanes/A/*.blood.in; do
    cp "$src" "$1/$(basename "$src" .in)"
done
cp lanes/A/io.c s3_v0.blood "$1/"
cat > "$1/package.blood" <<'END'
Package {
    name: "bloodkube"
    entry: "bloodkube.main"
    version: "0.1.0"
    ffi: Ffi {
        symbols: ["bk_a_*"]
        linux: Link { c_sources: ["io.c"] }
    }
}
END
