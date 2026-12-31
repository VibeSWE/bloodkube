# G1 offline boot, stock kubectl and embedded client

[G1](../../WORKSTREAMS.md#g1--offline-single-node) tests the combined role on a fresh ext4 volume in native KVM. A single installation supplies two independent client runs. The stock client uses a private TAP. The embedded client runs inside a guest with no NIC.

## Native results

Both targets passed installation, reboot, private sandbox preflight and the complete packaged workload lifecycle through both clients with network tracing. The staged source digest is `f662bc484295631c75cdd749b46f9dba6ef5d8c9fe6d75aeb2e857cf20756e40`.

| Target | Stock kubectl | Blood build | Binary SHA-256 prefix | Evidence |
| --- | --- | --- | --- | --- |
| ARM64 | v1.37.4 | 0.0.28 #cfa97bf2 | `8ec99db2e765` | [Guest](evidence/arm64.json) · [Q](evidence/arm64.q.json) · [Log](evidence/arm64.q.log) |
| AMD64 | v1.37.1 | 0.0.29 #5aee3638 | `b1befa0fb62f` | [Guest](evidence/amd64.json) · [Q](evidence/amd64.q.json) · [Log](evidence/amd64.q.log) |

Before installation, the [client checks](check_client.py) verify that malformed commands, credentials for another cluster and worker credentials presented as admin fail locally. Each binary also passed a fresh native Q run. F writes the literal `0.0.28` in its v0 identity format. The identity check covers stable cluster and node labels and preservation of the existing record. Use the build logs for compiler provenance. The guest clock is initialized from the host at each boot so certificate checks can run without a real-time clock driver.

During earlier preflight development, one intermediate AMD64 run stopped in the native D/E suite before the guest booted. A worker failed its normal child-exit check after the first sandbox DNS exchange. A full rerun with a higher CPU quota passed with the same executable hash. The cause remains unresolved.

The embedded-client runs initially hit an AMD64 temporary storage quota when copying the installation and a native API timeout during the revision recovery test on disk. The final full run used a private memory-backed TMPDIR and a sparse disk copy. All original API timeouts remained in force. The invalid-credential test now accepts a broken pipe as another possible TLS rejection, then requires an authenticated response.

## Run on each architecture

Use Linux, KVM access, the [Q prerequisites](../q/README.md), a native QEMU system emulator, a kernel with ext4, devtmpfs and virtio block support, cpio, e2fsprogs, GNU cp with sparse file support and a C compiler with static libc. Use a private TMPDIR with space for the build, three initramfs archives and two sparse disks. A memory-backed directory avoids storage contention in the native API recovery test, which commits over 1,000 revisions. Build with the pinned OpenSSL archives used by [F](../../lanes/F/README.md). The minimal guest uses the native ELF interpreter and glibc from the build host. The kernel must support the QEMU console and virtio transport. ARM64 can load a matching uncompressed virtio MMIO module.

Use an ordinary account with access to /dev/kvm and /dev/net/tun. The runner uses unprivileged user and network namespaces, iproute2, modprobe and zstd for compressed modules. The guest kernel needs seccomp user notification with syscall continuation, process_vm_readv, virtio_net, veth and support for user, PID, mount and network namespaces. No host mounts or privileged installation are needed. Run from the repository root and keep each report with its matching log.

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
2. The runner creates a blank 96 MiB ext4 disk and three initramfs archives in a disposable directory. The installer boots without a NIC. PID 1 checks that only loopback exists. The installer carries the candidate and temporary test credentials. The restart archive is built before either is added.
3. The guest copies the candidate to disk, checks a read-only plan against an empty state directory and applies twice. It checks exact journal contents, file identities and modification times. It unmounts the disk and requests a reboot. QEMU exits on reset so the runner can inspect the disk and remove the installer.
4. Before either client runs, the runner copies the unmounted installation disk for the embedded test. A fresh QEMU process boots the original disk with a different kernel boot ID. The guest rejects a conflicting node ID without changing the records. The runner connects the guest to a TAP in a fresh network namespace shared by QEMU and stock kubectl. The client has only loopback and the TAP. Neither end has an uplink or gateway.
5. The guest maps UID and GID 1000 into a one-user namespace and runs `start --controllers` twice. The first run allows only IPv4 loopback. The second adds `--test-link`. On each start the guest checks the executable inode of the supervisor, server and worker, runs `doctor`, checks both TCP listener tables and confirms that the embedded worker cannot read an unassigned Pod. With the link enabled, the client runs the workload sequence below. Shutdown releases the locks and closes the listeners.
6. A third QEMU process boots the untouched disk copy. Its initramfs carries the packaged manifests and disposable admin credentials. It has no candidate, external kubectl or network adapter. The supervisor uses its loopback-only profile throughout.
7. After each boot the host extracts and hashes the executable with read-only debugfs. The report records ordered serial and client observations, kernel and initramfs hashes and the first failure with serial context for boot errors. The logs and JSON provide consistency checks. They cannot independently authenticate the build.

## What gates scheduling

On every controller server start, the [API server](../b/server.blood.in) runs [D's preflight](../../lanes/D/runtime.blood) before opening either listener or reconciling the recovered store. It starts the embedded image as PID 1 in new user, PID, mount and network namespaces. The server compares all four namespace inodes against its own. The normal exec monitor must collect three healthy samples. The server verifies the private claim marker, log sequence `ABC` and exit status 37, reaps the probe and removes the temporary directory before reporting success.

The probe has no Pod, network lease or shared claim. A failed check prevents readiness. An interrupted run can leave a private `.preflight-*` directory under the state directory. A subsequent start creates a fresh directory and leaves existing workload data alone.

In an earlier ARM64 preflight failure check, a disposable guest set its user namespace limit to zero before starting the controllers. The sandbox clone failed, the supervisor never reported a ready server and the runner rejected the boot at the first missing preflight event.

## How the client connects

The default controller profile keeps its loopback listener. The explicit test flag adds only `192.0.2.2:6443` on guest eth0 and accepts only `192.0.2.1`. Both listeners use the same mTLS and API authorization checks. The harness requires a refused connection before activation and after shutdown.

The [stock client](link.py) uses a disposable home, empty kubeconfig, private discovery cache, fixture CA and the server name `red.bk.test`. A dummy bearer token suppresses the interactive username prompt for the request without a client certificate. Only the TLS certificate-required error passes that check. The stock run keeps the admin key outside the guest. The separate no-NIC run gives a temporary copy to the embedded client. With that certificate, `kubectl get pods -n ns -o json` performs discovery and a raw list confirms the empty namespace at revision zero. The temporary directory and network namespace disappear when the runner exits.

## Stock workload sequence

The [driver](guest_workload.py) uses the unmodified kubectl executable for every guest API operation. The guest console synchronizes the host with the supervisor and records process and filesystem observations. Only the guest supervisor restarts services. The controller and runtime run inside the installed binary.

1. List ConfigMaps, PersistentVolumeClaims, Deployments, ReplicaSets, Pods, Services and EndpointSlices in `ns`. All seven lists must be empty. Confirm that the server rejects the [Deployment](deployment.json) before its inputs exist.
2. Create the [ConfigMap](config.json), [local claim](claim.json), [Service](../c/service.json) and Deployment with `kubectl create --validate=false -f - -o json`. The server validates the packaged profile. The local provider prepares the private claim directory before the API commits a Bound claim. A live Deployment protects both inputs against deletion.
3. Use `kubectl get --raw` to watch Pods from the last acknowledged revision. Check the unbound Pending Pod, its binding to n1 and its Ready condition at revision 8. Read the owner references, ready replica counts and EndpointSlice target. The first Pod has UID `u6`.
4. Read the live journal with `kubectl logs -n ns demo-0`. PID 1 has written `A` at this point. Run `kubectl exec -n ns demo-0 -- /probe inspect`. The anchor enters the live sandbox using its pidfd. The embedded probe checks that /config/message is read-only and returns its projected value, Pod UID and /data/marker. An unsupported command must fail.
5. Restart the API and worker independently. Repeat the seven lists, logs and exec after each restart. The API objects, sandbox PID, network namespace inode and marker inode must remain unchanged.
6. Delete `demo-0` and watch the deletion and replacement. UID `u14` becomes Ready at revision 16. It has a new PID and network namespace. PID 1 retains the original marker and exec returns `uid=u14 marker=u6 config=guest-config`. The guest pins the old namespace through comparison so Linux cannot recycle its inode.
7. Delete the Deployment, Service, claim and ConfigMap. Compare all seven lists to the baseline. Confirm that both sandbox processes exited and the unpacked root is gone. The local volume retains its original marker. The node also retains the embedded image cache, exit records and API journal.

The data plane runs in a network namespace separate from the management interface. For each new routed Pod, the runtime leases 10.0.0.2 for a second sandbox. It checks that the workload's marker and settings are absent, then connects to 10.0.0.1:8080, 10.96.0.1:8081 and svc.ns.svc.cluster.local:8081. All three connections must return the current Pod UID before the runtime releases the client lease.

## Embedded client

The [embedded CLI](../b/client.blood.in) runs from the installed binary. [Guest PID 1](client.h) launches each command as UID 1001 with a private working directory containing ca.pem, admin.pem and admin.key. The server and worker use a different account. The older worker-scoped `kubectl get pod ns/name PORT` command keeps its existing credentials and authorization.

The profile targets namespace `ns` on the supervisor's reported loopback port. Run these examples from the private client directory with `PORT` set to the current port and the four JSON manifests present. The watch cursor and count below assume the empty store and creation order used by the test.

```bash
client=(bloodkube kubectl --cluster red --port "$PORT")
for file in config claim service deployment; do
    "${client[@]}" create -f "$file.json"
done
"${client[@]}" watch pods 3 3
"${client[@]}" get pods demo-0
"${client[@]}" logs demo-0
"${client[@]}" exec demo-0 -- /probe inspect
"${client[@]}" delete pods demo-0
"${client[@]}" watch pods 11 4
"${client[@]}" exec demo-0 -- /probe inspect
"${client[@]}" delete deployments demo
"${client[@]}" delete services svc
"${client[@]}" delete persistentvolumeclaims data
"${client[@]}" delete configmaps settings
```

The CLI reads JSON manifests, lists collections, gets individual objects, deletes by name and reads a bounded number of newline-delimited watch events from a revision. In the guest run, the watch replays the durable transitions after the initiating write. The API restart can change the port, so PID 1 updates the client arguments before the next request. Logs and exec use the same mTLS subresources as stock kubectl. Exec verifies the WebSocket handshake, stdout, success status and close frame.

The guest report keeps the command PID, exit code and output in `transcript`. The [checker](observations.py) matches each CLI PID to its connection to the active API port. It verifies the two watch sequences, object ownership, service targets, unchanged inventories across both restarts, live log and exec results, retained marker and seven empty collections after cleanup. It also requires the API to reject missing dependencies and deletion of in-use inputs.

## Network-attempt evidence

Before starting BloodKube, [PID 1](trace.h) installs an inherited seccomp notification filter in each guest. A separate observer reads destination addresses at entry to connect, sendto, sendmsg and sendmmsg. This includes attempts that never transmit packets. The filter fails the run on io_uring_setup. The observer ignores local Unix sockets, netlink and sends without a new destination. Each `NET` row records the guest PID, syscall, IP and port. The final count detects truncated traces.

Before the NIC comes up, PID 1 checks that a TCP connect to 203.0.113.1 port 443 and a UDP send to the same documentation address on port 53 both return ENETUNREACH. Those two controls must appear first on each boot. The installer may make no further IP attempts. Both workload boots must show the expected API ports, Pod and Service connections, cluster DNS and replies to client ephemeral ports. Unexpected destinations, absent controls and missing workload traffic fail validation. In a separate ARM64 negative test, a child repeated the blocked UDP attempt. The checker rejected the extra destination.

Both target reports recorded zero installer attempts, 28 guest IP calls for stock kubectl and 91 for the embedded lifecycle, excluding PID 1's two controls per boot. Each embedded transcript contains 64 CLI invocations matched to 64 loopback connections.

The trace covers conventional IP destination syscalls from the guest process tree. It observes requests before the kernel finishes them. It does not inspect packet contents, establish that connections succeeded or cover the external stock client. Guest isolation comes from the VM and network namespace configuration. The workload tests independently verify successful traffic.

## Scope and remaining qualification

This profile supports the single packaged probe, one local ReadWriteOnce claim and one ConfigMap key named `message` with 1–48 ASCII letters, digits, underscores or hyphens. The 1 MiB storage request selects the packaged volume and has no enforced quota. The ConfigMap and claim are create/delete resources. Client-side OpenAPI validation is disabled. Logs are a snapshot and exec supports the fixed noninteractive inspection command over WebSocket v5. These checks do not qualify arbitrary images, interactive shells or general Kubernetes compatibility.

Each guest report requires `install_reboot`, `sandbox_and_link`, `stock_lifecycle`, `embedded_lifecycle` and `network_attempts` for a target pass. The pair checker requires both architectures. The native Q reports precede guest qualification and retain their pending guest fields. The guest still uses a test PID 1 and disposable F issuer. Production installation, automatic service startup and certificate enrollment remain separate work.
