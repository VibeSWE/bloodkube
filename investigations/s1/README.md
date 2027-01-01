# S1 host, S2 embedded OCI, S3 Pod contracts and S4 replay · fixture v0

**One ELF per glibc target works for this probe.** Both link OpenSSL statically and run offline. They still need the system ELF loader, glibc and mounted procfs for self-exec. Native amd64 verification passed in an isolated namespace on an existing Linux installation. The combined probe passed the cgroup v2 PID budget test natively on both architectures. No G0, service manager or production runtime or TLS qualification is implied.

| Evidence | arm64 | amd64 |
|---|---|---|
| macOS cross-build, two matching builds each | [manifest](evidence/arm64.manifest), GLIBC through 2.38 | [manifest](evidence/amd64.manifest), GLIBC through 2.34 |
| Linux 6.17.8 OrbStack VM on Apple silicon | [native ISA](evidence/arm64.log) | [translated](evidence/amd64.log) |
| Offline syscall traces | [Ubuntu container](evidence/arm64.strace) | [Native Intel i7-10700, Btrfs](evidence/amd64.strace) |
| Native cgroup v2 PID budget | [Linux MacBook Air](evidence/arm64.budget.log) | [Mini PC 03](evidence/amd64.budget.log) |

Version requirements come from ELF symbol versions. Older distributions and musl remain untested. The VM used tmpfs. A process restart here does not establish persistence over power loss, filesystem failure or reboot.

## Live attempt recovery on Linux amd64

Run an independent owner from the same ELF when the requester may disappear
during execution. The [live recovery test](ownerprobe.py) kills the attached
requester after A and reconnects while the original probe is still running.
The owner keeps the pipes, Pod lock and responsibility for reaping the probe.
Run the [build recipe](#reproduce) first. On Linux amd64 with delegated
controllers, run the focused test from investigations/s1 with the same files
as the combined suite.

```sh
python3 -I budget.py --resources --owner-only .blood/work/amd64-host evidence/amd64.manifest
```

The combined `--contracts` run includes this test. Only the probe enters the
one-PID leaf. The owner and requesters remain in the disposable runner
cgroup. Use a private working directory and trusted inputs. Each owner
handles one assignment. No service installation or registration is required.

Mini PC 03 passed the [focused check](evidence/amd64.owner-focused.log)
and [full suite](evidence/amd64.owner.log) on Linux amd64 on Btrfs. Each
run exercised all five modes twice: direct, guarded, takeover, guard-loss
and launch-loss. All four owner-SIGKILL takeovers kept the original probe
PID, start time, namespace identity and Pod lock while its parent changed.
All four guard-loss trials kept the active owner and probe alive through
resume, ABC and exit 37. All four launch-loss trials exited 75 within the
bound after reaping the gated probe, removing root and releasing the Pod
lock, then refused three retries without a second launch. Every completion
trial checked one launch and reap, ten refused requests, ABC output, exit
37 and a duplicate retry with no file changes. Two builds matched byte for
byte.

Both runs used a private scratch directory on the Btrfs home filesystem
with TMPDIR set there. The first combined `--contracts` attempt hit the
unchanged 15-second S2 alarm in `s3probe.py` after reaping the probe
during a slow Btrfs fsync; the retry with the identical ELF passed. The
[previous build](evidence/amd64.pre-guard.manifest) covered requester
recovery on Btrfs before the standby was added. The
[syscall trace](evidence/amd64.strace) covers the S1/S2 lifetime run on
Btrfs. The new socket path is covered by the native owner tests.

The previous build’s [expiry check](evidence/amd64.owner-expiry.log) used the same
budget controls and a scratch driver. To repeat it, prepare the directory
as below and run the owner without attaching or resuming. After ready,
allow 110 seconds for the owner's 60-second deadline and cleanup. Confirm
exit 75, no owner.sock, root or reaped file, an empty probe leaf and a
pending pod.json. Submit the original assignment through the ordinary
attempt command and require exit 75 with no start.

### Owner protocol

Use the first [attempt](../s3/inputs/attempt.json) as stdin, closed at EOF,
for each command in the same prepared S3 directory. Initialize the identity
with `HOST start red </dev/null` and submit the first [resource](../s3/inputs/resource.json)
to `HOST s3-v0 red n1 resource` first.

1. `HOST s3-owner red n1` acquires the Pod lock, persists the pending
   assignment, starts the embedded probe and prints `ready` after A.
2. `HOST s3-attach red n1` reads `u1/1|PID|A|running` over a private
   Unix socket. Losing this process leaves the owner and probe alive.
3. `HOST s3-resume red n1` receives the same running line and allows B and
   C to proceed. The owner reaps the probe and publishes the receipt and
   terminal Pod before returning `u1/1|PID|ABC|37` to the client.
4. Repeat the assignment via `HOST s3-v0 red n1 attempt` to check the
   durable duplicate response. Ordinary S3 calls wait for the Pod lock.

The owner accepts only same-UID peers and compares the complete canonical
assignment, cluster and node. This is a trusted local fixture. Protect the
working directory. The socket uses Linux SOCK_SEQPACKET and SO_PEERCRED.
A pidfd tracks the child without relying on a reusable numeric PID.
The owner waits up to 60 seconds for resume and allows 30 seconds to finish.
A pause timeout stops the child and leaves the attempt pending.
The direct owner has no standby. A retry without a valid
terminal receipt still returns 75. Resume advances a gated probe, so this
test covers reconnecting to a live process with its original pipes, without
claiming continuous log streaming or general container recovery.

### Guarded recovery at the first record

Use `HOST s3-guard red n1` in step 1 to enable one takeover. The guard
becomes a Linux child subreaper and forks the active owner before the
namespace clone. It retains the Pod lock and copies of the two pipe ends.
Only the active owner advances the workload. Both processes stay outside
the one-PID workload cgroup.

The active owner records the probe PID on a private pipe after the A
snapshot and listener are ready. It invalidates this checkpoint before
sending the first resume response. If SIGKILL interrupts the active owner
during the pause, the guard verifies that the recorded PID is now its
live child and checks the exact snapshot before reopening the socket.
Wait for a second `ready` before requesting resume. The guard can then
read B and C, reap the original child and publish one terminal receipt.
The caller never supplies a PID. The guard cannot restart after its own
death, recover after reboot or safely replay an accepted resume. Losing
only the guard leaves the active owner and probe running. The attempt
can still resume and finish, without takeover cover.

If the active owner dies without a valid checkpoint, the guard closes the
gate, kills and reaps any adopted child, removes root and owner.sock and
exits 75. The attempt stays pending and the Pod lock is released. A
five-second deadline bounds this cleanup. If it expires, the guard still
exits 75 but may leave files behind.

The focused command above runs the direct owner, the guarded control,
an owner SIGKILL, a guard SIGKILL and an owner SIGKILL before the first
record twice each. The last case uses the test entry point
`HOST s4-guard red n1`. It behaves like s3-guard but prints `launched` and
parks the active owner after the probe enters its leaf and before the
first gate byte.

The takeover case also kills the attached requester. It checks that only the probe's parent changes,
the original pidfd stays live, and no second launch occurs. A missing
checkpoint, stale snapshot or uncertain outcome cannot authorize a new
launch. Inspect pending state manually if the guard fails.

## S4 replay on Linux amd64

The [replay report](S4.md) compares the pinned Blood DST lab with actual writer death and recovery in the combined ELF. Run the build and checks below. The `--contracts` option also [kills the actual S3 attempt writer](S4.md#s3-attempt-writes) before and after publication. The earlier arm64 evidence excludes S3 and S4.

## S3 Pod contracts on Linux amd64

The [native integration run](evidence/amd64.s3.log) matched all 13 results from [S3](../s3/README.md) for resource, auth and attempt, including values, effects and retry behavior. Mini PC 03 ran the [S3 ELF](evidence/amd64.s3.manifest) under the PID, CPU and memory budgets with private loopback. Two builds compared byte for byte. The current syscall trace covers S1/S2 on the live owner build. The separate budgeted run covers the S3 rows. The [previous amd64 manifest](evidence/amd64.s2.manifest) identifies the earlier PID and resource-only logs. All arm64 and Darwin harness evidence below predates S3. No arm64 Linux build or run was performed for S3.

### Reproduce

From the repository root on the Pro, use the pinned tools described below and a fresh sysroot path.

```sh
set -e
export PATH="$HOME/.blood/toolchains/v0.0.28:$PATH"
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test -k s3 --engine native
BLOOD_NO_VERDICT_CACHE=1 blood test
blood lint
(cd investigations/s3 && python3 -B extract.py | diff - schema.json && shasum -a 256 -c SHA256SUMS && python3 -B check.py)
cd investigations/s1
./sysroot.sh amd64 .blood/clean/amd64
BLOOD=$HOME/.blood/toolchains/v0.0.28/blood ./build.sh amd64 .blood/clean/amd64
./exercise.sh amd64
```

On an amd64 Linux host with user delegation as described below, retain the relative paths for budget.py, probe.py, s3probe.py, s4probe.py, ownerprobe.py, the manifest, ELF, sibling s3/s4.json and s3 inputs and golden directories. From investigations/s1 run

```sh
python3 -I budget.py --resources --contracts .blood/work/amd64-host evidence/amd64.manifest
```

The root checks passed with 9 focused and 10 total uncached tests, zero lint findings, four matching schema inputs and 18 verified file digests. The frozen producer regenerated all eight pairs twice. Build, store, lease and endpoint remain model comparisons. The S3 trace images are synthetic. Execution uses S2's real embedded image and verifies its digest against the host manifest.

### Runtime behavior

Run `HOST start red </dev/null` once in an empty private working directory. Each subsequent `HOST s3-v0 red n1 LANE` reads one JSON object from stdin and emits one versioned S3PackV0 with a single result. The harness interleaves the three streams in order and compares the reconstructed arrays with S3's unchanged golden files. Each row starts a fresh process. The staged build imports the repository's shared version, DTOs and authorization predicate. No Python or golden files are needed by the host.

* `resource` consumes S3ResourceV0. The first assignment binds the key and local node. Status updates retain their own revision and phase. UID replacement or deletion clears attempt state and the reader snapshot. A late delete for u1 leaves u2 assigned to n2.
* `auth` consumes S3AuthV0. The trusted caller's node, principal, verb, key, UID and assigned node must agree with durable state. The fixture uses trusted identity inputs without credential authentication.
* `attempt` consumes S3AttemptV0. Authorized, increasing assignments run S2 synchronously using the actual UID/attempt for worker recovery. Only u1/1 and u1/2 launched. Duplicate delivery and the late exit for u1/1 left the files unchanged. The completed attempt remains the desired identity, so a repeated exit for it is a duplicate.
* `observed` is a local read extension using the same authorization row. It returns the last verified S2 record in value, for example `u1/2|PID|ABC|37`. The input phase Running is distinct from the actual terminal observation. No Kubernetes API server, wire codec or concurrent workload scheduler is involved.

The host serializes S3 commands with an advisory file lock. It durably records a pending start in pod.json before launching and replaces it with the terminal record after reaping. A mismatched cluster or node returns 65. An exact retry can publish a pending attempt’s verified terminal record without starting a second probe. Unresolved attempts return 75. Use one trusted Pod key per directory and keep standalone OCI commands separate from S3 sessions.

## Combined S1 + S2 fixture v0

The original S2 files from commit `222547f` remain unchanged. Their README describes the standalone experiment. The combined build stages S2's Blood anchor, reader and stale-attempt test beside S1. stage.py checks the expected entry point and worker call site before adapting them. A changed interface fails the build. The Linux package compiles native.c and owner.c alongside the TLS bridge. Darwin only tests host behavior and the pure Blood regressions.

pack.sh runs the original packer twice with the target image's cc (native build uses local cc), compares the two layouts, and supplies image.h to the C compiler. build.sh verifies exactly one byte-for-byte layout in the resulting ELF. The manifest and layout digests are in each build manifest. The arm64 image matches S2's standalone result. No loose image or installed OCI runtime is needed at startup. This is a trusted single-file image fixture. It materializes a temporary executable from the embedded bytes, so the data mount must allow execution.

Run `HOST oci CLUSTER` from a private empty working directory or one initialized by `HOST start CLUSTER`. Identity mismatch exits 65 before launch. On Linux, the anchor owns the child in user, mount and PID namespaces and re-execs its own `oci-worker ATTEMPT read|park` role. The harness verifies the first reader is killed and reaped, B arrives during the outage, a stale attempt sees no logs, the next reader sees AB, and the same probe exits 37 with ABC. The anchor succeeds with exit 0 after reaping the workers and removing root/probe and root. The final snapshot and identity remain until harness cleanup. This proves reader recovery with a live anchor only. Snapshot access assumes trusted local callers.

Docker's default policy returned EPERM at namespace clone. The arm64 runner uses a per-container syscall allowlist with a default denial, allowing ordinary process creation, the exact S2 namespace clone (0x30020011) and private recursive mount flags (0x44000). The trace container also needs ptrace for its own children. All capabilities are dropped, no-new-privileges is set and the only network is loopback. The translated amd64 run explicitly skips OCI. Use the native trace for amd64 recovery.

## Native cgroup v2 PID budget

The pre-S3 combined ELFs passed on Btrfs on the Linux MacBook Air (arm64, Linux 7.3.0-11-1-ARCH, systemd 262.2) and Mini PC 03 (amd64, Linux 7.2.8-9-omarchy, systemd 262.1). The earlier syscall traces use lifetime-only mode, so their budget warnings refer to separate runs. The [standalone S2 report](../s2/README.md) records its original environment.

Run as an ordinary user with a systemd user manager, delegatable pids controller, unprivileged user and network namespaces, ip, util-linux with unshare --keep-caps and setpriv, Python 3 with ssl, and OpenSSL 3 CLI. Use an executable filesystem. From investigations/s1, put the corresponding original ELF under .blood/work. Only budget.py, probe.py, the matching manifest and ELF need to travel to the target. The ELF and manifest may instead be given as absolute paths from a private scratch directory.

```sh
set -eu
case "$(uname -m)" in
  aarch64) arch=arm64 ;;
  x86_64) arch=amd64 ;;
  *) exit 2 ;;
esac
findmnt -T . -no FSTYPE
python3 -I budget.py ".blood/work/$arch-host" "evidence/$arch.manifest"
```

The runner checks the ELF SHA-256 and passes the expected OCI manifest digest to the harness. It requests a unique transient user scope with `Delegate=pids` and checks that only the runner occupies it. The runner moves itself to a child before enabling pids inside the scope, then creates a sibling probe leaf with `pids.max=1`. No existing workloads, parent limits or persistent service configuration are changed. The harness uses private loopback and drops setup capabilities before executing the tests.

1. A disposable control child enters the leaf and attempts one fork. Both kernels returned EAGAIN and incremented the leaf's pids.events max counter to one. The control exited before S2 used the leaf.
2. S2 moved the gated probe into the empty leaf and verified the exact PID, pids.current=1 and pids.max=1. The anchor and readers stayed outside. Both runs recovered AB after SIGKILL, rejected the stale reader and reported ABC and exit 37. Restart, identity and TLS assertions also passed.
3. After reap, S2 checked empty membership. The runner independently checked zero tasks, removed the leaf and exited. systemd collects the transient scope. The runner does not install a service.

Missing PID delegation at the controller check returns 77. Scope creation or assertion errors fail the run. No automatic downgrade occurs. Docker's read-only cgroup mount cannot run this test. The original `probe.py --lifetime-only` skips budgeting, and running probe.py without a leaf or skip flag returns 77 after the unbudgeted checks. The default budget runner covers the PID controller only. Anchor failure and host reboot remain outside the fixture.

## CPU and memory enforcement on native amd64

[Mini PC 03 results](evidence/amd64.resources.log) use the pre-S3 combined ELF and the same isolation as the PID test. From investigations/s1 on Linux amd64 with cpu, memory and pids delegated and swap accounting available, run

```sh
findmnt -T . -no FSTYPE
python3 -I budget.py --resources .blood/work/amd64-host evidence/amd64.manifest
```

The test uses a quota of 20 ms per 100 ms (20% of one CPU), a 32 MiB memory cap, zero swap and one PID. These values are fixture choices. Both runs passed. Figures below describe the first run. The runner reads back the limits, runs two disposable controls sequentially, then gives the empty, still-limited cgroup to S2. Only one test process occupies it at a time.

* A CPU-bound child used about 121 ms of CPU time. The cgroup reported six throttled periods and 422,175 µs throttled. The assertion requires increases in both throttling counters. Timing varies with scheduling.
* A child attempted to touch 48 MiB and received SIGKILL. The local memory counters showed limit pressure, one OOM event and one OOM kill. The test requires both the signal and local counter changes, so a generic process failure cannot pass.
* The embedded probe ran under all three controllers, used 637 µs of CPU time and raised no additional memory events. Worker recovery, stale-attempt rejection, exit 37, cleanup and the surrounding host and TLS checks passed. The workload that exceeded each limit was a separate control child. The short OCI probe itself stayed within budget.

Only amd64 was tested with these additional limits. The anchor and readers remain outside the probe leaf. No limit applies to other user processes.

## Original S1 + S2 recipe on the Pro (commit 506865f)

From the repository root on macOS 26.6.2 arm64, with Blood 0.0.28 (#43475fb3, store vintage #b6a0044a), Homebrew LLVM and LLD 23.1.7, existing OrbStack and cached images only. The scripts use the installed absolute Blood path (override with BLOOD), require the exact version and stage the nested package with local archives in an ignored temporary directory. Run the nested tests through build.sh so those inputs are present. No dependency fetch or image pull. Use a fresh sysroot destination for each extraction.

```sh
"$HOME/.blood/bin/blood" check
BLOOD_NO_VERDICT_CACHE=1 "$HOME/.blood/bin/blood" test
cd investigations/s1
set -e
for arch in arm64 amd64; do
  ./sysroot.sh "$arch" ".blood/clean/$arch"
  ./build.sh "$arch" ".blood/clean/$arch"
  /opt/homebrew/opt/llvm/bin/llvm-readelf -dV ".blood/work/$arch-host"
  ./exercise.sh "$arch"
done
./trace-arm.sh
./build.sh darwin
python3 probe.py .blood/work/darwin-host --host-only
```

Root check and test passed (1 executed uncached). The native Darwin build ran nested blood check and blood test (2 executed, passed) and the [Darwin harness](evidence/darwin.log) passed with TLS 1.2. Its Homebrew openssl@3.5 objects warned about macOS 26 vs the 15 deployment target. This only covers the current Mac. Linux tests ran the actual cross-built executables. No Linux Blood compiler ran here.

Build inputs in images.sh are local image IDs for rust:1-trixie and tinybirdco/tinybird-local:latest. The latter supplies Ubuntu development files for this experiment only. The trace uses the pinned local exeuntu image in trace-arm.sh. Binary outputs stay in .blood/work. Package input details and SHA-256 values are in each manifest. The first direct cross-link of even `namespace sone` with `pub fn main() {}` and `blood build sone.main --offline --target aarch64-unknown-linux-gnu -o host` failed with missing Scrt1.o and -lc, likewise x86_64-unknown-linux-gnu. The BLOOD_CC clang wrapper supplies the extracted sysroot. Omitting arm64's extra static archives reproduces undefined inflate and ZSTD symbols.

## Expected and observed

The harness uses a private temporary working directory, umask 077 and a single writer. The supervisor supplies the cluster ID. It generates disposable TLS material outside the target using the OpenSSL CLI and serves only 127.0.0.1 on an ephemeral port. Python, CLI and strace are test tools. The target receives only absent PATH, HOME, cache and OpenSSL paths plus the TLS port when needed. Docker disables external networking, drops capabilities, uses uid 65534, a read-only root, an empty loader cache and writable temporary storage. No service is registered.

* `exec` must become `child` with the same PID. Both Linux logs match. The Linux bridge uses execl on /proc/self/exe. Darwin resolves its own path separately.
* `start alpha` writes exact bytes before readiness and blocks on supervisor stdin. SIGKILL after readiness, then start again. Both runs preserved alpha, replaced the inode while the old descriptor still read alpha and left no temp sibling. Blood's Fs.write_durable with Stable stages an exclusive sibling. Each trace confirms successful file fsync, close, renameat and parent fsync in order. A post-rename sync failure could leave a published file. There is no concurrent bootstrap arbitration or hostile-directory protection.
* `start beta` twice must exit 65 with identity mismatch and leave alpha and its inode intact. Both did. This fixture stores a non-secret identifier only.
* `tls` must deliver “ok” to the trusted peer. Both Linux runs negotiated TLS 1.3. `wrong-name` with the same trusted certificate returned 66 (hostname mismatch). Replacing trust.pem with an unrelated certificate returned 67 (self-signed peer untrusted). Setup failures return 70 and cannot satisfy either assertion.
* Each trace contains ten target launches, one self-exec check, four reader self-execs, one embedded /probe exec and three loopback connects. No other executable ran in the target trees. The loader probes preload and opens the empty cache, then loads system libc. TLS also opens trust.pem and may read /etc/localtime. No downloaded data, module or user cache was needed.

## Native amd64 result

Mini PC 03 ran the combined Mac-built ELF on Linux 7.2.8-9-omarchy, glibc 2.44 and tmpfs. The remote SHA-256 matched the manifest. The saved lifetime-only trace used an empty loader cache with the random scratch path replaced by `<scratch>`. The host was already provisioned. Isolation covered networking, the loader cache, environment and scratch data. Host files remained visible.

Mapping the outer user to root and dropping capabilities made the nested uid_map write of "0 0 1" fail with EPERM. Preserve the ordinary UID in the outer namespace. One traced startup also exceeded the previous ten-second harness timeout.

To repeat, put only amd64-host, probe.py and trace.sh in a fresh private executable directory under /dev/shm. Run from that directory as a regular user with unprivileged user namespaces enabled. The private mount disappears on exit. The test drops capabilities before launching strace. Remove the scratch directory afterwards.

```sh
set -eu
umask 077
echo 'b29c5828c7a0b528f559bf2134f1b47d4ffbb095d4d5abc3094cb9dc485de4f8  amd64-host' | sha256sum -c -
export TMPDIR="$PWD"
touch empty-cache
unshare --map-current-user --keep-caps -nm --propagation private sh -ec '
  mount --bind empty-cache /etc/ld.so.cache
  ip link set lo up
  ip -brief link
  setpriv --inh-caps=-all --ambient-caps=-all --bounding-set=-all --no-new-privs ./trace.sh ./amd64-host --manifest sha256:7c631a589ed27d442b9282498b98bf00026ff555d06941459d8f6806d710bad2
'
```

## Further clean Linux checks

On each disconnected clean Linux machine with loopback, procfs, compatible glibc, Python 3 with ssl, OpenSSL 3 CLI, binutils and strace already available, place the corresponding ELF in .blood/work alongside this fixture as on the Pro. No compiler or provider development files are needed to exercise it. Run as an ordinary user from investigations/s1 on a local disk. The trace requires permission to trace one's own children.

```sh
set -eu
case "$(uname -m)" in
  aarch64) arch=arm64 ;;
  x86_64) arch=amd64 ;;
  *) exit 2 ;;
esac
host=".blood/work/$arch-host"
grep "  $host$" "evidence/$arch.manifest" | sha256sum -c -
readelf -lWdV "$host"
mkdir -p .blood/disk
TMPDIR="$PWD/.blood/disk" ./trace.sh "$host" > ".blood/$arch.native"
cat ".blood/$arch.native"
```

Compare against the assertions above. Inspect every exec, clone/fork, open, sync, rename and connection. trace.sh follows target descendants and omits harness setup. It explicitly uses lifetime-only mode. Any additional child creation requires inspecting its full trace before accepting. Record kernel, CPU, libc, mount and results separately. For an independent native build with the same Blood revision, clang, file, glibc headers and static development archives already present, run `./build.sh "$arch"` then `python3 probe.py ".blood/work/$arch-host" --lifetime-only`. This native build path is unverified. It assumes Debian multiarch library directories (override LIBDIR) and the compression dependencies in the manifests. Compare shipped digests before rebuilding.

## Provider handoff

S1 used the documented Blood Ffi Link c_sources, lib_dirs and libs plus two allowlisted extern service calls. Local uniquely named .a copies prevent accidentally selecting shared libssl or libcrypto. The C client binds TCP, OpenSSL initialization without config, context and session lifetime, explicit trust, peer and DNS-name verification, handshake, write, error mapping and cleanup. No Blood pre-alpha TLS or new crypto. TLS server bindings, client authentication, key rotation, SNI for virtual hosts, deadlines and production error handling remain with S1/F.

The cached OpenSSL 3.5.7 and Ubuntu 3.0.2 builds prove the link path only. Before shipping, F should select one supported patched provider line for both targets, verify sources and archive hashes, record build options and an SBOM, review Apache-2.0 license and notices for OpenSSL, zlib and zstd redistribution terms, Blood runtime notices and system glibc obligations. Track upstream and distro advisories, rebuild and redistribute both ELFs on security updates, then rerun rejection, dependency and native trace checks. System libssl updates cannot patch these embedded copies.
