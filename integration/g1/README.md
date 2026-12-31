# G1 offline installation and reboot

This first part of [G1](../../WORKSTREAMS.md#g1--offline-single-node) tests the combined role on a fresh ext4 volume in a native KVM guest. The full G1 gate remains pending.

## Native results

Both targets passed the install and reboot checks. The staged Blood and C source digest is `450f3d64bffccd2c170ee7fe0a34e4aa89b5bc2a32d0f67907a9f7191aa4feca`.

| Target | Blood build | Binary SHA-256 prefix | Evidence |
| --- | --- | --- | --- |
| ARM64 | 0.0.28 #cfa97bf2 | `9cf922893af6` | [Guest](evidence/arm64.json) · [Q](evidence/arm64.q.json) · [Log](evidence/arm64.q.log) |
| AMD64 | 0.0.29 #4ad347e3 | `b6485bd24fb6` | [Guest](evidence/amd64.json) · [Q](evidence/amd64.q.json) · [Log](evidence/amd64.q.log) |

The AMD64 compiler changed after PR #2. Its new binary passed a fresh native Q run before installation. F still writes the literal `0.0.28` in its v0 identity format. The identity check covers stable cluster and node labels and preservation of the existing record. Use the build logs for compiler provenance. The guest clock is initialized from the host at each boot so certificate checks can run without a real-time clock driver.

## Run on each architecture

Use Linux, KVM access, the [Q prerequisites](../q/README.md), a native QEMU system emulator, a kernel with ext4, devtmpfs and virtio block support, cpio, e2fsprogs, and a C compiler with static libc. Build with the pinned OpenSSL archives used by [F](../../lanes/F/README.md). The minimal guest uses the native ELF interpreter and glibc from the build host. The kernel must support the QEMU console and virtio transport. ARM64 can load a matching uncompressed virtio MMIO module.

Use an ordinary account. No host mounts or privileged installation are needed. Run from the repository root and keep each report with its matching log.

```sh
set -e
export BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1 BLOOD_JOBS=1
case "$(uname -m)" in
  aarch64) arch=arm64 ;;
  x86_64) arch=amd64 ;;
  *) exit 2 ;;
esac
export KERNEL=/usr/lib/modules/$(uname -r)/vmlinuz
# Only for ARM64 kernels with virtio MMIO built as a module
if [ "$arch" = arm64 ] && [ -f "/lib/modules/$(uname -r)/kernel/drivers/virtio/virtio_mmio.ko" ]; then
    export VIRTIO_MMIO_MODULE="/lib/modules/$(uname -r)/kernel/drivers/virtio/virtio_mmio.ko"
fi
mkdir -p /tmp/bk-g1
out=/tmp/bk-g1/$arch
integration/run g1 --report "$out.json" >"$out.q.log" 2>&1
```

For a different guest kernel set `KERNEL` and select its matching module if needed. The recorded AMD64 run used `/usr/lib/modules/7.2.11-arch1-1/vmlinuz`. The ARM64 run used the host's 7.3.0-11-1-ARCH kernel and its virtio MMIO module.

Check the archived evidence locally. To check fresh results, collect the six files from the two machines in one directory and pass it to `check.py --reports DIR`.

```sh
python3 -B integration/g1/check.py
python3 -B -m unittest discover -s integration/g1 -v
```

## What the run measures

1. The build runs the five native Q suites and their negative controls against one candidate. Each guest run uses that same executable. The checker validates the Q pair, including the shared staged source digest, and compares the installed executable on disk with each target's own Q record.
2. The runner creates a blank 96 MiB ext4 disk and two initramfs archives in a disposable directory. Both guests run with no NIC. PID 1 checks that only loopback exists. The installer carries the candidate and temporary test credentials. The restart archive is built before either is added.
3. The guest copies the candidate to disk, checks a read-only plan against an empty state directory and applies twice. It checks exact journal contents, file identities and modification times. It unmounts the disk and requests a reboot. QEMU exits on reset so the runner can inspect the disk and remove the installer.
4. A fresh QEMU process boots the same disk with a different kernel boot ID. The guest checks that a conflicting node ID is rejected without changing the records. It runs the persisted binary with `start --controllers`, checks the executable inode for all three processes and runs `doctor`. The only TCP listener must bind IPv4 loopback. An embedded worker request for an unassigned Pod must be denied. Shutdown releases both service locks and closes the listener.
5. The host extracts and hashes the executable with read-only debugfs after each boot. The report records ordered serial observations, kernel and initramfs hashes, and the first failure with serial context for boot errors. The logs and JSON are consistency evidence. They cannot independently authenticate the build.

## Remaining qualification work

The guest uses a test PID 1 and the disposable F issuer. A production installer, automatic host-service startup, local certificate enrollment and network-attempt tracing remain open. The guest has no external test link. The stock client and workload checks in the Q log run on the host before the VM starts.

Next, run the private sandbox preflight inside the guest before enabling a dedicated isolated client link. Complete the ConfigMap, claim, Deployment, Service, exec, logs, second-sandbox traffic, API and worker restart, Pod replacement, volume and cleanup checks from both clients. A passing installation report always leaves `g1` pending.
