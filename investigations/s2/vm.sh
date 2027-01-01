#!/bin/bash
# Boot a diskless native guest using local inputs. No host cgroup writes.
set -euo pipefail
: "${QEMU:?path to native QEMU}" "${BUSYBOX:?path to static native BusyBox}" "${KERNEL:?path to native kernel image}"
cd "$(dirname "$0")"
scratch=$(mktemp -d)
tmp=$scratch/pkg
mkdir "$tmp"
trap 'rm -rf "$scratch"' EXIT
cp main.blood native.c probe.S pack.py "$tmp/"
case ${1:-} in
    --combined|--resilience)
        if [[ $1 == --resilience ]]; then cp -R resilience "$tmp/"; fi
        provider=$(realpath "${OPENSSL_BUILD:?native OpenSSL build directory}")
        cp investigations/s1/{host.blood,package.blood,bridge.c,probe.py} "$tmp/"
        patch --batch -F0 -d "$tmp" -p1 < g0/combine.patch
        mkdir -p "$tmp/vendor/lib"
        cp -R "$provider/include" "$tmp/vendor/"
        for lib in ssl crypto; do
            cp "$provider/lib$lib.a" "$tmp/vendor/lib/libs1$lib.a"
        done
        if ! command -v clang >/dev/null; then export PATH="$HOME/.blood/native-tools:$PATH"; fi
        export BLOOD_CC="$PWD/g0/clang-safe" G0_FLAGS="$tmp/flags"
        export BLOOD_CPU=generic BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
        export BLOOD_CACHE_DIR="$scratch/cache" BLOOD_RT_NOCACHE=1 BLOOD_OBJ_CACHE="$scratch/obj"
        ;;
    "") cp package.blood "$tmp/" ;;
    *) exit 2 ;;
esac
cd "$tmp"
mkdir -p guest/{bin,dev,etc,lib,proc,sys,work}
python3 pack.py
blood load .
blood check
blood test
if [[ -e host.blood ]]; then
    blood build sone.main --offline --opt 2 -o guest/s2
    grep -q -- '-O2 .*-fno-vectorize -fno-slp-vectorize' flags
    sha256sum vendor/lib/*.a guest/s2
    readelf -d guest/s2 > dynamic
    if grep -E 'NEEDED.*lib(ssl|crypto)' dynamic; then exit 1; fi
    touch guest/combined
else
    blood build --offline -o guest/s2
fi
ldd guest/s2
python3 -c 'from pathlib import Path; assert Path("image.tar").read_bytes() in Path("guest/s2").read_bytes()'
mkdir guest/usr
ln -s ../lib guest/usr/lib
cp /lib/libc.so.6 guest/lib/
case $(uname -m) in
    aarch64)
        cp /lib/ld-linux-aarch64.so.1 guest/lib/
        machine=virt,accel=kvm,gic-version=3,highmem=off
        console=ttyAMA0 ;;
    x86_64)
        ln -s lib guest/lib64
        cp /lib64/ld-linux-x86-64.so.2 guest/lib/
        machine=pc,accel=kvm
        console=ttyS0 ;;
    *) echo "unsupported guest architecture" >&2; exit 2 ;;
esac
cp "$BUSYBOX" guest/bin/busybox
ln -s busybox guest/bin/sh
echo 'tester:x:1000:1000::/work:/bin/sh' > guest/etc/passwd
echo 'tester:x:1000:' > guest/etc/group
cat > guest/run-test <<'TEST'
#!/bin/sh
set -e
id
test "$(id -u)" = 1000
cat /proc/self/cgroup
if [ ! -e /combined ]; then exec /s2; fi
/s2 exec > trace
cat trace
read before pid < trace
test "$before" = before
test "$(tail -1 trace)" = "after $pid"
/s2 start alpha </dev/null
test "$(cat identity)" = alpha
rc=0
/s2 oci beta || rc=$?
test "$rc" = 65
test "$(cat identity)" = alpha
test ! -e snapshot
echo S1_IDENTITY_PASS
exec /s2 oci alpha
TEST
cat > guest/init <<'INIT'
#!/bin/sh
export PATH=/bin
/bin/busybox --install -s /bin
trap 'poweroff -f' EXIT
set -e
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t cgroup2 none /sys/fs/cgroup
uname -a
if [ -e /resilience ]; then sh /resilience; fi
cd /sys/fs/cgroup
echo +pids > cgroup.subtree_control
mkdir test
echo +pids > test/cgroup.subtree_control
mkdir test/anchor test/probe
echo 1 > test/probe/pids.max
chown 1000:1000 test/cgroup.procs test/probe/cgroup.procs /work
export S2_TEST_LEAF=/sys/fs/cgroup/test/probe
cd /work
sh -ec '
    echo $$ > /sys/fs/cgroup/test/anchor/cgroup.procs
    exec setuidgid tester sh /run-test
'
test ! -e root
cat snapshot
echo
test -z "$(cat "$S2_TEST_LEAF/cgroup.procs")"
test "$(cat "$S2_TEST_LEAF/pids.current")" = 0
rmdir /sys/fs/cgroup/test/anchor "$S2_TEST_LEAF" /sys/fs/cgroup/test
echo S2_VM_PASS
INIT
if [[ ${1:-} == --resilience ]]; then source resilience/prepare.sh; fi
chmod 755 guest/init
(cd guest && find . -print0 | cpio -o -0 -H newc --owner=0:0 --quiet) > initrd
vm=("$QEMU" -M "$machine" -cpu host -smp 2 -m 512
    -nodefaults -nographic -serial stdio -monitor none -nic none -no-reboot
    -kernel "$KERNEL" -initrd initrd -append "console=$console quiet panic=1 rdinit=/init")
if [[ ${1:-} == --resilience ]]; then
    timeout 90 python3 resilience/cut.py "${vm[@]}"
else
    timeout 45 env LD_LIBRARY_PATH="${QEMU_LIB:-}" "${vm[@]}" | tee serial
    grep -qx S2_VM_PASS < <(tr -d '\r' < serial)
fi
