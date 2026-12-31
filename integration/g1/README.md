# G1 offline boot, sandbox preflight and isolated kubectl

This first part of [G1](../../WORKSTREAMS.md#g1--offline-single-node) tests the combined role on a fresh ext4 volume in a native KVM guest. The full G1 gate remains pending.

## Native results

Both targets passed installation, reboot, two private sandbox preflights and isolated stock kubectl access. The staged source digest is `924bde0f4c4f5c7de41028f977e094cfd1a2e44b071c6b62a57de5a713076201`.

| Target | Stock kubectl | Blood build | Binary SHA-256 prefix | Evidence |
| --- | --- | --- | --- | --- |
| ARM64 | v1.37.4 | 0.0.28 #cfa97bf2 | `b5fba354a0b1` | [Guest](evidence/arm64.json) · [Q](evidence/arm64.q.json) · [Log](evidence/arm64.q.log) |
| AMD64 | v1.37.1 | 0.0.29 #67953a98 | `5c6b0a5db548` | [Guest](evidence/amd64.json) · [Q](evidence/amd64.q.json) · [Log](evidence/amd64.q.log) |

Each binary passed a fresh native Q run before installation. F writes the literal `0.0.28` in its v0 identity format. The identity check covers stable cluster and node labels and preservation of the existing record. Use the build logs for compiler provenance. The guest clock is initialized from the host at each boot so certificate checks can run without a real-time clock driver.

One intermediate AMD64 run stopped in the native D/E suite before the guest booted. A worker failed its normal child-exit check after the first sandbox DNS exchange. A full rerun with a higher CPU quota passed with the same executable hash. The cause remains unresolved.

## Run on each architecture

Use Linux, KVM access, the [Q prerequisites](../q/README.md), a native QEMU system emulator, a kernel with ext4, devtmpfs and virtio block support, cpio, e2fsprogs, and a C compiler with static libc. Build with the pinned OpenSSL archives used by [F](../../lanes/F/README.md). The minimal guest uses the native ELF interpreter and glibc from the build host. The kernel must support the QEMU console and virtio transport. ARM64 can load a matching uncompressed virtio MMIO module.

Use an ordinary account with access to /dev/kvm and /dev/net/tun. The runner uses unprivileged user and network namespaces, iproute2, modprobe and zstd for compressed modules. The guest needs virtio_net and support for user, PID, mount and network namespaces. No host mounts or privileged installation are needed. Run from the repository root and keep each report with its matching log.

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

For a different guest kernel set `KERNEL` to /usr/lib/modules/RELEASE/vmlinuz so modprobe finds the matching network modules. Select its matching MMIO module if needed. The recorded AMD64 run used `/usr/lib/modules/7.2.11-arch1-1/vmlinuz`. The ARM64 run used the host's 7.3.0-11-1-ARCH kernel and its virtio MMIO module.

Check the archived evidence locally. To check fresh results, collect the six files from the two machines in one directory and pass it to `check.py --reports DIR`.

```sh
python3 -B integration/g1/check.py
python3 -B -m unittest discover -s integration/g1 -v
```

## What the run measures

1. The build runs the five native Q suites and their negative controls against one candidate. Each guest run uses that same executable. The checker validates the Q pair, including the shared staged source digest, and compares the installed executable on disk with each target's own Q record.
2. The runner creates a blank 96 MiB ext4 disk and two initramfs archives in a disposable directory. The installer boots without a NIC. PID 1 checks that only loopback exists. The installer carries the candidate and temporary test credentials. The restart archive is built before either is added.
3. The guest copies the candidate to disk, checks a read-only plan against an empty state directory and applies twice. It checks exact journal contents, file identities and modification times. It unmounts the disk and requests a reboot. QEMU exits on reset so the runner can inspect the disk and remove the installer.
4. A fresh QEMU process boots the same disk with a different kernel boot ID. The guest rejects a conflicting node ID without changing the records. The runner connects the guest to a TAP in a fresh network namespace shared by QEMU and stock kubectl. The client has only loopback and the TAP. Neither end has an uplink or gateway.
5. The guest runs `start --controllers` twice. The first run allows only IPv4 loopback. The second adds `--test-link`. On each start the guest checks the executable inode of the supervisor, server and worker, runs `doctor`, checks both TCP listener tables and confirms that the embedded worker cannot read an unassigned Pod. Shutdown releases the locks and closes the listeners.
6. After each boot the host extracts and hashes the executable with read-only debugfs. The report records ordered serial and client observations, kernel and initramfs hashes and the first failure with serial context for boot errors. The logs and JSON provide consistency checks. They cannot independently authenticate the build.

## What gates scheduling

On every controller server start, the [API server](../b/server.blood.in) runs [D's preflight](../../lanes/D/runtime.blood) before opening either listener or reconciling the recovered store. It starts the embedded image as PID 1 in new user, PID, mount and network namespaces. The server compares all four namespace inodes against its own. The normal exec monitor must collect three healthy samples. The server verifies the private claim marker, log sequence `ABC` and exit status 37, reaps the probe and removes the temporary directory before reporting success.

The probe has no Pod, network lease or shared claim. A failed check prevents readiness. An interrupted run can leave a private `.preflight-*` directory under the state directory. A subsequent start creates a fresh directory and leaves existing workload data alone.

For a separate ARM64 failure check, a disposable guest set its user namespace limit to zero before starting the controllers. The sandbox clone failed, the supervisor never reported a ready server and the runner rejected the boot at the first missing preflight event.

## How the client connects

The default controller profile keeps its loopback listener. The explicit test flag adds only `192.0.2.2:6443` on guest eth0 and accepts only `192.0.2.1`. Both listeners use the same mTLS and API authorization checks. The harness requires a refused connection before activation and after shutdown.

The [stock client](link.py) uses a disposable home, empty kubeconfig, private discovery cache, fixture CA and the server name `red.bk.test`. A dummy bearer token suppresses the interactive username prompt for the request without a client certificate. Only the TLS certificate-required error passes that check. The admin key stays on the client. With that certificate, `kubectl get pods -n ns -o json` performs discovery and a raw list confirms the empty namespace at revision zero. The temporary directory and network namespace disappear when the runner exits.

## Remaining qualification work

The guest uses a test PID 1 and disposable F issuer. Production installation, automatic host-service startup, local certificate enrollment and network-attempt tracing remain open. The full workload checks in the native Q log still run outside the guest.

Next, create a ConfigMap, claim, Deployment and Service through the guest API. Verify readiness, exec, logs, second-sandbox traffic, API and worker recovery, Pod replacement, volume continuity and cleanup with the stock and embedded clients. The report keeps `g1` pending even when `install_reboot` and `sandbox_and_link` pass.
