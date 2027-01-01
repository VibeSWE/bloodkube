# Shared offline build. The caller owns the temporary work directory.
export PATH="$HOME/.blood/toolchains/v0.0.28:/opt/homebrew/bin:$PATH"
export BLOOD_CPU=generic BLOOD_OFFLINE=1
blood --version | grep -F 'blood 0.0.28 (#43475fb3, store vintage #b6a0044a)'
clang=/opt/homebrew/opt/llvm/bin/clang
"$clang" --version | head -1
docker --context orbstack info --format '{{.OperatingSystem}} {{.KernelVersion}} {{.Architecture}} {{.Driver}}'
cat > "$work/clang" <<'WRAPPER'
#!/bin/sh
exec /opt/homebrew/opt/llvm/bin/clang --sysroot="$SYSROOT" "$@"
WRAPPER
chmod +x "$work/clang"
export BLOOD_CC="$work/clang"

build_worker() {
    arch=$1
    case "$arch" in
        arm64)
            target=aarch64-unknown-linux-gnu
            image=sha256:65630931ba8c125ada0ab8cdfc8ee3f62f9636b139b2445c09e0c8f3840a8731 ;;
        amd64)
            target=x86_64-unknown-linux-gnu
            image=sha256:69deb0bfb1a22637af0af917ab48b0c09a702b520fd186cb283edc18cc0c60ed ;;
    esac
    echo "$target $image"
    guest=(docker --context orbstack run --rm --pull=never --network none
           --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges
           --platform "linux/$arch" --entrypoint /bin/sh)
    export SYSROOT="$work/$arch-root"
    mkdir "$SYSROOT" "$work/$arch"
    # Same development inputs as S1, limited to the C toolchain and runtime.
    "${guest[@]}" --read-only "$image" -ec '
        t=$(gcc -dumpmachine)
        dpkg-query -W libc6-dev >&2
        cd /usr/lib/$t
        set -- *.o libc.* libc_nonshared.* libm.* libmvec.* libpthread.* libdl.* librt.* libgcc_s.* ld-linux*.so.*
        cd /
        {
            echo usr/include
            echo usr/lib/gcc/$t
            if [ -d usr/lib/linux/uapi ]; then echo usr/lib/linux/uapi; fi
            for f do echo "usr/lib/$t/$f"; done
        } | tar cf - -T -
    ' | tar xf - -C "$SYSROOT"
    ln -s usr/lib "$SYSROOT/lib"
    if [[ $arch == amd64 ]]; then
        mkdir "$SYSROOT/lib64"
        ln -s ../usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 "$SYSROOT/lib64/"
    else
        ln -s aarch64-linux-gnu/ld-linux-aarch64.so.1 "$SYSROOT/usr/lib/"
    fi
    python3 -B -c 'import crash_replay as c, sys; c.build(c.Path(sys.argv[1]), sys.argv[2])' "$work/$arch" "$target"
    file "$work/$arch/worker"
    (cd "$work/$arch" && shasum -a 256 worker > worker.sha256)
}
