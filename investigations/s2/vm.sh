#!/bin/bash
# Boot a diskless native guest using local inputs. No host cgroup writes.
set -euo pipefail
: "${QEMU:?path to native QEMU}" "${BUSYBOX:?path to static native BusyBox}" "${KERNEL:?path to native kernel image}"
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp package.blood main.blood native.c probe.S pack.py "$tmp/"
cd "$tmp"
mkdir -p guest/{bin,dev,etc,lib,proc,sys,work}
python3 pack.py
blood load .
blood check
blood test -k s2
blood build --offline -o guest/s2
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
    exec setuidgid tester sh -ec "id; cat /proc/self/cgroup; exec /s2"
'
test ! -e root
cat snapshot
echo
test -z "$(cat "$S2_TEST_LEAF/cgroup.procs")"
test "$(cat "$S2_TEST_LEAF/pids.current")" = 0
rmdir /sys/fs/cgroup/test/anchor "$S2_TEST_LEAF" /sys/fs/cgroup/test
echo S2_VM_PASS
INIT
chmod 755 guest/init
(cd guest && find . -print0 | cpio -o -0 -H newc --owner=0:0 --quiet) > initrd
timeout 45 env LD_LIBRARY_PATH="${QEMU_LIB:-}" "$QEMU" \
    -M "$machine" -cpu host -smp 2 -m 512 \
    -nodefaults -nographic -serial stdio -monitor none -nic none -no-reboot \
    -kernel "$KERNEL" -append "console=$console quiet panic=1 rdinit=/init" \
    -initrd initrd | tee serial
grep -qx S2_VM_PASS < <(tr -d '\r' < serial)
