# S3 contract pack v0

This is an isolated feasibility comparison. The Python producer models one fixed stream per interface. Blood decodes inputs and frozen responses separately and checks the transitions without calling Python. Both use the repository root as the Blood test working directory. No package or toolchain changes are required.

## Reproduce

On the integrated branch, the focused lint command below checks all S3 Blood sources in the root package. The historical clean full-package lint runs below used the isolated S3 branch. Full lint on the integrated branch also checks other lanes.

Run from the repository root with Blood 0.0.28 on PATH. On this Mac the executable is `$HOME/.blood/bin/blood`. These are also the verification commands for a Linux host with the same compiler.

```sh
blood --version
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test -k s3 --engine native
BLOOD_NO_VERDICT_CACHE=1 blood test
blood lint s3_*.blood investigations/s3/handoff.blood
cd investigations/s3
python3 -B extract.py | diff - schema.json
shasum -a 256 -c SHA256SUMS
python3 -B check.py
scratch=$(mktemp -d)
python3 -B produce.py "$scratch"
python3 -B check.py "$scratch/lease.json"
python3 -B check.py "$scratch"
```

The last two commands compare a single named provider response or all eight responses. Substitute your adapter's output path. JSON whitespace and key order may differ. The no-argument check verifies frozen hashes, regenerates twice in scratch space, compares exact bytes, checks S4 and OCI data, then corrupts a scratch lease result. With no local IR it explicitly skips raw extraction. Run the extraction command separately to require source verification. SHA256SUMS covers both sides of all pairs and both reference inputs. Change semantics only with a coordinated version bump, reviewed input and output changes, and refreshed digests.

## Owner handoff

For each row use `inputs/NAME.json` in order from empty state and compare against `golden/NAME.json`. Run `blood test -k "s3 NAME" --engine native` from the root. Input arrays inherit v0 from the pack. Output `version` must equal the shared FIXTURE_VERSION. Row i maps to results[i]. A trace row starts a fresh run.

| NAME | Producer → consumers | Expected and observed in the model |
| --- | --- | --- |
| build | F → D, E, Q | Install combined role once, repeat without writes, reject blue cluster while retaining red. |
| store | A → B | Create at expected revision 0, replay request a, conflict on another create. List one=revision 1, update to 2, compact to 2, expire resume from 1. |
| resource | B → C, D, E | Assign u1, accept Running once, delete, reuse ns/p with u2. Even a newer delete for u1 leaves u2. |
| auth | F → B, D | Trusted node n1 may get its assigned Pod twice. Deny the replacement assigned to n2. |
| attempt | C via B → D | Duplicate assignment starts nothing. Attempt 2 replaces 1. Later exit of 1 leaves u1/2 active. |
| lease | E → D | Same add returns 10.0.0.1. Replace with s2, keep 10.0.0.2 on late s1 delete. |
| endpoint | C via B → E | Route ready once, withdraw on terminating, retain deletion watermark 3 against replay of revision 1. |
| trace | Q → all | Both crash windows and clean control recover to A then B exactly once. |

### Internal conventions

`code` is a closed v0 outcome checked by s3_valid_result. `value` carries the retained identity, cursor, list snapshot, decision subject or route as shown in the pair. `effect` records the intended durable delta, with an empty string for no mutation. A start or bind replaces the prior desired record. Endpoint effects retain the watermark even with no route. `retry` is none for terminal outcomes including duplicates, reread for conditional conflict (submit a new request), relist for expired watch (resume from the fresh snapshot). Reuse a request ID only for identical content. Unknown commit outcomes retry the same ID. Trace retry records the action actually taken.

The store uses one key, monotone local revisions, an inclusive compaction floor for valid cursors and a list snapshot at the current revision. Equal event revisions mean identical redelivery. A Pod key can be reused, its UID identifies one lifetime. Attempts increase per UID on the assigned node. Lease identity includes the sandbox. The node principal and assignment are trusted inputs. The adapters cover only these sequences, without authentication, multi-key transactions, concurrent writers, arbitrary operations or persistence.

### Schema boundary

RustKube revision supplied as `77df699cc8fa13cb435c035fc19dd1678015bed1`, path `apigen/ir/v1.37.3`. The four original byte hashes and all selected JSON names and protobuf tags are in schema.json. extract.py reads `~/.local/share/bloodkube/inputs/<revision>/<path>` or an explicit directory, checks each SHA-256 before parsing, selects messages by name and projects fields by json and tag. The selected names and expected tags came from the task. To reproduce from a read-only checkout replace the extraction step with:

```sh
rev=77df699cc8fa13cb435c035fc19dd1678015bed1
ir=$(mktemp -d)
for file in meta_v1.json core_v1.json discovery_v1.json apps_v1.json; do
  git -C "$HOME/Projects/rustkube" show "$rev:apigen/ir/v1.37.3/$file" > "$ir/$file" || exit 1
done
python3 -B extract.py "$ir" | diff - schema.json
```

For a wire adapter split ns/p into metadata.namespace and metadata.name, use metadata.uid, map assignment to spec.nodeName and status to status.phase. Kubernetes metadata.resourceVersion and ListMeta.resourceVersion are opaque strings. A owns their translation to internal cursors. EndpointSlice endpoints use addresses and conditions.ready/terminating. Deletion is an event. Fixture state, revision, attempt, sandbox, principal, effects, retry and trace fields belong to the internal model. No Kubernetes JSON codec, protobuf serialization, defaulting or full schema validation was tested.

### S4 comparison

s4.json transcribes the supplied VibeSWE/blood-dst example at `18df8e682d66eecf986fc8a2c6e5481697f0b80d`, `examples/bloodkube-s4/traces.json`. It supplies the common actions, draws, cut labels and observation oracle. The mapping is provisional. Seed and power draw identify a recorded case. The explicit cut selects stable bytes. Newlines commit records. The recovered mask counts A as bit 0 and B as bit 1 before retry.

* Seed 0, cut 1, power 700 recovered mask 3. Lost reply after sync led to dedup and acknowledgement without append.
* Seed 1, cut 2, power 519 recovered mask 1. Trimmed the trailing B byte and synced B once on retry.
* Seed 3, cut 0, power 561 recovered mask 3. Both acknowledgements preceded restart, with no retry.

All ordered observations, tokens, masks and final WAL matched twice. Each run ended with `A\nB\n` and total 2. The embedded OCI manifest and config strings in golden/trace.json are synthetic empty-layer Linux amd64 and arm64 fixtures. Hash the UTF-8 string contents without trailing newlines. They exercise digest handoff only. S2 must supply runnable probe images.

## Local evidence and limits

MacBook Pro, macOS 26.6.2 (25G83), Darwin 25.6.0 arm64, Python 3.9.6. `blood --version` reported `blood 0.0.28 (#43475fb3, store vintage #b6a0044a)`. Compiler binary Mach-O arm64, native test target macOS arm64. Commands above used the installed compiler via PATH.

* Compile-only check passed. Lint returned zero findings. Native focused run executed 9/9 passing, full default run executed 10/10 passing with verdict cache disabled.
* All four local IR digests and selected tags matched, extraction diff empty. No checkout at ~/Projects/rustkube for an independent Git cross-check. All 18 frozen file digests passed.
* Two generated packs matched byte for byte. Both adapter comparison commands passed. Changing the stale lease effect to release s2 produced the expected `lease.json: incompatible v0 output`. Blood independently rejected stale mutation and expired-without-relist.
* No blocking local check. Trace and durable effects are simulations. No actual disk fault, network, clock, scheduling, DST token execution, Blean translation, runtime, host install or Linux target was exercised. This does not establish G0.

## A → B storage handoff · initial in-memory baseline

From the repository root run:

```sh
blood check
blood lint
python3 -B investigations/s3/store_handoff.py
BLOOD_NO_VERDICT_CACHE=1 blood test
python3 -B investigations/s3/check.py
```

The runner sets S3_STORE_OUTPUT to a temporary store.json and disables verdict caching. The native Blood test drives the single-key provider in s3_store.blood, derives the watch cursor from the list response and serializes the seven replies. The Blood consumer decodes that pack and compares every field. Python independently checks the exported file against golden/store.json, then changes the expired retry to none and requires rejection. No fixture or digest changes are needed.

Observed on the same macOS arm64 Blood 0.0.28 toolchain above: check passed, lint clean, 4/4 focused native store tests and 13/13 full package tests passed. All seven responses matched, including exactly two accepted puts and a compaction floor of 2. The incompatible retry was rejected. The original eight-pair regression passed again.

Additional adapter checks beyond frozen v0:

* Relist after expiration returned ns/p=two@2. A watch at the floor succeeded.
* With another write before relist, B resumed at 3 while the floor remained 2.
* A delayed duplicate of request a returned revision 1 after compaction without overwriting revision 2. Changed content under the same accepted ID was rejected.
* B rejected a missing relist instruction and a snapshot from another key.

The local branches inspected contained no production A or B implementation. This temporary provider keeps receipts in memory and only accepts watches at the current head or below the compaction floor. It does not stream events, persist writes, translate opaque wire resource versions or exercise concurrent clients. The extra recovery checks are local probes outside the frozen seven-row contract.

## A → B disk-backed store and API cursors

Run `python3 -B investigations/s3/store_handoff.py` from the root. The in-memory test exports its replies through S3_STORE_OUTPUT. For the durable provider the runner builds `s3handoff.main` offline, passes the v0 store requests on stdin and supplies a fresh scratch journal path as the only argument. The executable emits the response pack on stdout and writes the list token to the adjacent `.cursor` file before the restart test. It expects the v0 sequence ending in an expired watch.

The updated runner creates a private scratch directory, runs both providers, compares each export with the original seven frozen responses, and starts a second native test process with the first process's WAL and list token. It checks that retrying leaves the journal byte-identical. All exported files and test journals are temporary. No external services are required.

### Storage contract

Use `S3Journal { path, generation, key }` with a trusted private parent directory and a unique, stable generation for each newly provisioned store. Call `s3_create` once. Reopen by passing the same descriptor to `s3_transact`, `s3_api_list` or `s3_api_watch`. Missing journals fail on open. The generation must change if a journal is replaced with a new history. Use one canonical path per store so all callers share the same advisory lock.

* Creation uses Blood's stable durable replacement, including parent directory sync. A header binds format 0, generation and key. Locked transactions reconstruct state from the file, check conditional revisions and accepted request IDs, append successful puts and compactions, sync with `.Stable`, and close before returning success. A failed write or sync has an unknown outcome. Retry a put with the same ID and content.
* Each mutation line contains a decimal CRC32, a space, the Blood 0.0.28 JSON encoding of S3StoreV0 and LF. A complete valid line is replayable even if its reply was lost. Recovery validates complete records, truncates only a non-LF-terminated suffix and syncs before serving recovered data. Corrupt complete records fail closed. CRC32 detects accidental damage and provides no authentication. Keep this version's encoding stable or migrate the journal.
* Compaction persists a logical watch floor. It retains the full journal and put receipts. Every operation replays and syncs the file. Receipt lookups are linear and full replay can be quadratic. This implementation targets small single-key histories. It has no physical reclamation, replication or multi-key transactions.

### API boundary

`s3_api_list` returns items and a snapshot from the same locked read. Only `metadata.resourceVersion` uses the pinned Kubernetes ListMeta shape. Return this opaque string unchanged to `s3_api_watch`. The API encodes versioned, canonical URL-safe base64 JSON scoped to generation and key. Tokens are neither secret nor proof of permission. The caller must authorize access separately.

The API returns a finite batch of changes strictly after the cursor through the locked head. Each event carries its own resume token. A cursor at the compaction floor is valid. Below the floor, the API returns 410 Expired with relist and no events. Discard the old token, list again, then resume from that list's metadata. Invalid, foreign and future cursors fail validation. These are Blood functions with JSON projections. There is no HTTP server, live streaming or full Kubernetes resource codec. The original internal v0 result strings and all frozen files are unchanged.

### Results on the MacBook Pro

Blood 0.0.28 (#43475fb3, store vintage #b6a0044a), macOS arm64. Compile check passed, lint clean, 8/8 native store tests passed, 1/1 fresh-process restart test passed, 17/17 package tests passed with verdict caching disabled. Both exports matched all seven frozen results. The original Python regression passed twice-generated comparisons and the runner rejected the mutated retry.

The second process recovered revisions 1 and 2 as duplicate receipts, rejected the original revision 1 token at floor 2 and left exactly three mutation lines. Native tests also observed ordered catch-up, successful resume at the floor, relist at revision 3 after another write, and rejection of mismatched generation, key and future revision. A missing final LF and a partial UTF-8 suffix were trimmed on disk. A damaged complete record was rejected without modifying its bytes.

The files, sync calls and process restart are real. Lost delivery is modeled by discarding a reply and torn bytes are explicitly staged. No forced process kill, physical power cut, concurrent writer stress, Linux execution or S4 provider injection was performed. Next, Q can inject faults around append, sync and delivery on Linux and compare the recovered state with these cases.

## S4 fault injection against the S3 journal · 2026-12-31

From the repository root, use the installed 0.0.28 compiler. This Mac's default moved to 0.0.29. The subshell confines the PATH change to these commands.

```sh
(
  set -e
  export PATH="$HOME/.blood/toolchains/v0.0.28:$PATH"
  blood --version
  blood check
  blood lint
  python3 -B investigations/s3/crash_replay.py
  python3 -B investigations/s3/store_handoff.py
  BLOOD_NO_VERDICT_CACHE=1 blood test
  python3 -B investigations/s3/check.py
)
```

The replay runner copies the package metadata and current Blood journal, store, cursor and contract sources into a temporary directory. It adds crash_worker.blood.in as main.blood there and runs `blood build bloodkube.main --offline --dev -o <scratch>/worker`. No entry point or fault switch is installed in the shared package. The public transaction path always selects S3FullRecord. The worker uses a separate Blood S3Append layer only for the incomplete B append. Both layers use the same stable write helper.

The worker maps A and B to conditional puts on counter with values 1 and 2. The parent receives sync and acknowledgement signals over a pipe. After a worker signals its cut and blocks on stdin, the parent sends SIGKILL to that child and checks the exit signal. No timing delays determine a cut. The control also receives SIGKILL, after both replies. Recovery runs in a fresh process and retries run in another fresh process only if B went unanswered.

The parent checks each complete record's CRC32, revision, key, value and request ID independently. It compares the recovered watch events with the committed prefix and checks the repaired bytes before retry. The S4 mask maps A to bit 0 and B to bit 1. The oracle's A/B WAL is a projection of decoded request IDs. The physical log also contains the header, checksums and JSON. Each run must match s4.json and golden/trace.json. The two repetitions must match each other on ordered observations and the exact file bytes at all three stages.

| Token | Cut and expected action | Observed twice | Bytes at crash / after recovery / after retry |
| --- | --- | --- | --- |
| bt1_2_s4_0_1_700 | After B sync, suppress reply, retry as duplicate | Mask 3, 10 observations, no append | 207 / 207 / 207 |
| bt1_2_s4_1_2_519 | Sync B without LF, kill with lock held, trim and retry | Mask 1, 9 observations, one new B | 206 / 128 / 207 |
| bt1_2_s4_3_0_561 | After both replies, recover without retry | Mask 3, 7 observations, no retry | 207 / 207 / 207 |

All six native runs finished with one A and one B. An additional negative run changed the expected penultimate lost-reply observation in memory from dedup-B to sync-B. The comparison rejected it. No frozen files changed.

Environment: macOS 26.6.2 arm64, Python 3.9.6, Blood 0.0.28 (#43475fb3, store vintage #b6a0044a). Compile check passed, lint clean, 8/8 focused store tests, 1/1 restart test and 17/17 full package tests passed. Both storage adapters matched all seven v0 replies. The independent Python regression matched all four source digests, eight pairs and three model cases.

Evidence boundary: the native adapter controls the append prefix, delivery and process termination. Sync markers follow successful Blood stable-sync calls, without independent device instrumentation. The OS, filesystem cache, physical media, clock and scheduler remain live. The supplied decisions select fixed cuts. Seed, power draw and token identify cases only. No local Blood DST checkout was found at ~/Projects/blood-dst. This run did not execute the DST engine, translate with Blean, cut physical power or verify Linux. Q's next comparison is to run the same observations with the pinned DST provider and Linux VM power-loss controls. G0 remains open.

## Linux VM journal replay · 2027-01-01

Run `investigations/s3/linux_replay.sh` from the repository root on the MacBook Pro. The existing OrbStack VM must be running with the two local image IDs in the script. The runner uses the S1 cross-build approach with Blood 0.0.28 #43475fb3, Homebrew Clang 23.1.7 and LLD. It extracts temporary glibc sysroots from cached rust:1-trixie (arm64) and tinybirdco/tinybird-local:latest (amd64) images by immutable ID. No pulls, installs, host bind mounts, daemon changes or VM restarts are needed. The [run log](linux_replay.log) includes image IDs, ELF digests and guest versions. Only randomized scratch paths were normalized.

The same Blood worker and Python assertions used in the Mac experiment ran inside disposable containers on OrbStack Linux 6.17.8-orbstack-00308-g8f9c941121b1. The guest verified the executable digest, UID 65534 and overlayfs scratch filesystem. Networking was disabled and all capabilities dropped. The files lived in the guest writable layer through each SIGKILL and fresh-process recovery. Containers were removed after the run.

* Native arm64 (aarch64-unknown-linux-gnu) passed six of six runs.
* Translated amd64 (x86_64-unknown-linux-gnu) passed six of six runs on the same arm64 kernel.

On each target both repetitions matched all ordered events, pre-retry masks, retry decisions and final IDs in the unchanged S4 oracle and v0 trace pack. The dropped reply retained 207 bytes and deduplicated B. The torn tail shrank from 206 to 128 bytes and one append restored 207. The acknowledged control retained 207 bytes without retry. The two builds per target during verification also yielded the same SHA-256. Host checks with the pinned compiler passed `blood check`, `blood lint`, `BLOOD_NO_VERDICT_CACHE=1 blood test` (17/17), `python3 -B investigations/s3/crash_replay.py` and `python3 -B investigations/s3/check.py`.

These are process-crash tests inside a running Linux VM. The shared VM and its page cache remained live. This leaves whole-VM power loss, native x86_64 execution and upstream DST injection unverified for this journal. A hard-stop test needs an isolated disposable VM with a disk retained across boots and an external controller to collect the same barrier signals.

## Whole-VM hard stops on persistent ext4 · 2027-01-01

Run `python3 -B investigations/s3/vm_replay.py` from the repository root on the MacBook Pro. The [verification log](vm_replay.log) records the kernel and worker digests, barriers, all 18 guest boot IDs and the measured byte counts. Scratch paths are normalized. This extends the Linux process tests above to loss of the guest kernel and its page cache.

The offline build uses the same Blood 0.0.28 #43475fb3 arm64 ELF as the process replay, native Swift and Apple's Virtualization framework. OrbStack supplies a pinned local Linux 6.17.8 kernel and runs unprivileged, offline build containers from the cached rust:1-trixie and ubuntu:22.04 images. See linux_build.sh and vm/build.sh for immutable inputs. The runner ad hoc signs only its temporary launcher with the virtualization entitlement. No VM registration, host mounts, networking, host package installation or administrative access is needed.

Each trial starts with a fresh copy of a clean 32 MiB ext4 disk. The launcher creates only new 2-vCPU, 512 MiB VMs with a read-only root and the trial disk attached as a writable virtio device using uncached I/O and full synchronization. The guest init mounts the disk, drops supplementary groups and switches to UID/GID 65534 before executing the Blood worker. The initial initramfs approach failed to mount root before any test ran. The reproducible runner uses a read-only ext4 root instead.

1. Boot a writer. Observe the sync and reply markers over the serial console. At the worker's blocking barrier, the external controller calls `VZVirtualMachine.stop` without asking the guest to shut down. It requires the stopped state and checks the disk's ext4 needs-recovery flag.
2. Cold boot with the same disk. Inspect the WAL after ext4 mount and before application recovery. Validate the recovered watch batch, repaired bytes, retry decision and final bytes against the same S4 and v0 fixtures used for process crashes. Force-stop this recovery VM too.
3. Cold boot again with no retry. Require the exact final bytes before and after recovery, both events in order and no extra append. Force-stop the verifier. Assert different kernel boot IDs throughout. Delete the temporary disks when the suite ends.

All six trials passed. The two lost-reply runs recovered mask 3 and deduplicated B with 207 bytes unchanged. The two torn writes recovered mask 1, trimmed 206 bytes to 128 and reached 207 after one retry. The two acknowledged controls recovered mask 3 and retained 207 bytes without retry. Every third boot confirmed A and B exactly once. The ext4 recovery flag was clear before first use and set after every forced stop.

Regression commands from the repository root, using the pinned compiler on PATH as above: `blood check`, `blood lint`, `BLOOD_NO_VERDICT_CACHE=1 blood test` (17/17), `python3 -B investigations/s3/check.py`, `python3 -B investigations/s3/crash_replay.py` (six Mac runs) and `investigations/s3/linux_replay.sh` (12 Linux process runs) all passed.

This tests abrupt virtual power loss on arm64. The physical Mac and storage controller stayed powered. The incomplete write is the deliberately synced record prefix from the existing S4 adapter. Random sector tearing, host power loss, native x86_64 VM cuts and upstream DST execution remain outside this evidence.

## Native x86_64 KVM hard stops · 2027-01-01

Run from the Mac repository root with authenticated SSH to the authorized KVM host:

```sh
investigations/s3/kvm_replay.sh "${KVM_HOST:?set KVM_HOST to user@host}"
```

The [verification log](kvm_replay.log) records the compiler, image and binary hashes, machine, barriers and 18 distinct guest boot IDs. The Mac cross-build used Blood 0.0.28 #43475fb3 and the same x86_64 worker SHA-256 as the translated process run. Only the staged guest payload, harness and frozen oracles went to the host. The Mac and Linux staging directories are temporary.

The KVM host ran Linux 7.2.5-3-omarchy on an Intel Core i9-13900HK with QEMU 11.1.2 and Python 3.14.8. The unprivileged runner used a private directory on Btrfs because /tmp is memory-backed. It booted the readable kernel from /usr/lib/modules with a minimal RAM root and a persistent 32 MiB raw ext4 data disk per trial. Virtio PCI, block and ext4 drivers were built in. The helper can also package matching driver modules for the guest. No host modules were loaded or packages installed.

Each VM requires KVM and host CPU mode. The controller checks QMP query-kvm for both present and enabled before accepting any guest markers. Each guest reports x86_64 and UID 65534. There is no guest NIC or host directory mount. At each serial barrier, the controller sends SIGKILL only to the QEMU child it launched and verifies the exit signal. The data disk uses cache=none and must show the ext4 recovery flag after each stop. The same arm64 assertions apply to the three boots per trial, including byte-for-byte stability after the recovery VM is forced off.

All six trials passed. Both lost replies recovered mask 3, deduplicated B and kept 207 bytes. Both incomplete records recovered mask 1, trimmed 206 bytes to 128 and reached 207 after one append. Both controls recovered mask 3 without retry. Every third boot recovered exactly A and B. Both repetitions matched the S4 observations and the frozen trace results.

Earlier attempts are excluded. An initramfs console node initially masked a missing devtmpfs mount, fixed by checking for /dev/null. A subsequent verification boot timed out after 30 seconds without serial output. Its cause was undetermined. The final configuration adds a virtual entropy device, kernel diagnostics and a 60-second startup deadline. It retains all trace and disk assertions. A second complete run of this configuration also passed all 18 boots, and the remote scratch directory check found no leftovers.

Local regressions with Blood 0.0.28 on PATH passed `blood check`, `blood lint`, `BLOOD_NO_VERDICT_CACHE=1 blood test` (17/17), `python3 -B investigations/s3/check.py` and `python3 -B investigations/s3/vm_replay.py` (18 arm64 boots). The native KVM run tests abrupt loss of guest memory and kernel state. It leaves physical power, storage controller failure, random sector tearing and upstream DST engine execution outside the measured boundary.

## Upstream Blood DST integration · 2027-01-01

Both [macOS arm64](dst/arm64.log) and [Linux x86_64](dst/amd64.log) ran the unmodified upstream S4 example and the S3 journal with the upstream disk provider. The two logs match after the platform and compiler lines. Scratch paths are normalized. This closes the upstream replay gap in the earlier VM reports for these three traces.

Reproduce from the repository root with an authenticated SSH connection to a Linux host with the pinned checkout:

```sh
host=${DST_HOST:?set DST_HOST to user@host}
investigations/s3/dst/run.sh --remote "$host"
investigations/s3/dst/linux.sh "$host"
```

The first command runs on the Mac with a read-only Git archive from the host. The second stages only the adapter, journal sources, comparison code and fixtures on Linux. For a local checkout use `investigations/s3/dst/run.sh "$HOME/Projects/blood-dst"`. Both runners use scratch workspaces and offline dev builds. The checkout and root package metadata stay unchanged. The scratch package needs the Fs capability for the append layers. The replay program explicitly provides std.sys.SimFs over dst.disk.FromNow.

The pin is VibeSWE/blood-dst `18df8e682d66eecf986fc8a2c6e5481697f0b80d`. Both runs compared the archived examples/bloodkube-s4/traces.json byte for byte with s4.json before compiling. The SHA-256 was `db2eefd859407f03f49391659d8ef1713a186b509b21fe4bda96b3467dc7eb0d`. Blood 0.0.28 reported compiler #43475fb3 on Darwin 25.6.0 arm64 and #de7e0ab5 on Linux 7.2.5-3-omarchy x86_64, both with store #b6a0044a.

The journal adapter records the two decisions from a seeded Blood tape, then consumes the exact draws under strict replay. It writes the real S3 record format, injects the selected reply or prefix cut and calls dst.disk.power_loss with the second draw. It reopens through the API watch path, retries only unanswered B and verifies another simulated crash leaves both events and the final journal intact. The comparison uses the same CRC, recovery and retry checks as the native process and VM runners. It compares the normalized trace with the upstream executable, frozen observations and golden results. The upstream example stores request IDs alone, so physical journal comparison uses the S3 bytes across replays.

On each platform all three recordings matched two strict in-process and two fresh-process replays per token. Seed 0 deduplicated B at mask 3, seed 1 repaired the fragment at mask 1, and seed 3 needed no retry at mask 3. The invalid suite, out-of-range decisions, wrong draw counts and malformed token were rejected. All five original native tests and the additional journal test passed. Across power draws 0 through 15 stable acknowledgements survived and the planted upstream LazySync layer lost at least one acknowledged write as expected.

The root regression passed `blood check`, `blood lint`, `BLOOD_NO_VERDICT_CACHE=1 blood test` (17/17), and `python3 -B` applied to check.py, store_handoff.py and crash_replay.py under investigations/s3. The native executables simulate disk loss. The adapter explicitly controls reply delivery and the torn prefix. This run does not exercise physical power loss, Blean, arbitrary scheduling or a general fault campaign. Q can extend coverage by sweeping additional write and sync boundaries with the same journal assertions.

## Power cuts at every journal edge · 2027-01-01

`dst/run.sh` now also sweeps every mutating disk edge that the real S3 journal makes: each open that can create, write, sync, truncate and rename. The v0 data, the three recorded cases and their comparison are unchanged. The commands are the same as in the previous section. The sweep uses `dst.disk.FromNow`, `count_edges`, `edges` and `power_loss` from the pinned blood-dst, and arms each cut with the `Cut` operation of `std.sim.Disk`. An observing layer labels the edges as the disk counts them.

| Scenario | Starts from | Steps under test | Edges | Cases |
| --- | --- | --- | --- | --- |
| 0 | empty disk | create, put A, put B, compact 1, put C | 30 | 1952 |
| 1 | A stored, first byte of B stored | put B | 7 | 480 |
| 2 | A stored, B torn inside its two-byte character | put B | 7 | 480 |
| 3 | A stored, B without its final LF | put B | 7 | 480 |

Each scenario runs once to the end, then stops before and after each edge. Each of these ends in two ways, with 16 power draws each:

- Power loss. The disk keeps none, a part or all of the unsynced bytes. Tears can fall on any byte.
- Stopped process. The next process reads the unsynced bytes. The power goes only after recovery has served them.

Expected after every cut:

- The journal holds the acknowledged steps, and at most the one unanswered step more. Only a journal whose creation was not acknowledged can be missing.
- Recovery removes a torn tail and nothing else. List and watch match the stored steps, and what they served survives a second power loss.
- The caller repeats the unanswered step. A stored put answers `duplicate` with its first revision and adds no bytes. Otherwise it answers `ok`. The remaining steps follow.
- The final bytes are exact, survive another power loss, and a late retry of every put changes nothing.

`edges.blood.in` checks this inside the simulator and runs each case twice. `edges.py` decodes the journals with its own parser, and requires the exact edge list, all cases, and an old, a torn and a whole record after a cut behind the write. It repeats 224 tokens in fresh processes. The edge list is frozen in `edges.py`, so a changed write or sync in the journal needs a reviewed change there.

Six planted bugs show that the checks can fail: an append without sync, the upstream LazySync, recovery without truncate, a record appended twice, and recovery without the file sync or without the directory sync. All are caught and their tokens repeat.

A failure prints its evidence and a token. From the repository root, use the runner to build in scratch space and replay a single case. Status 1 means a failed check and 2 means the token names no case.

```sh
# Same cut in the fixed implementation (exit 0) and the planted regression (exit 1).
S3_EDGE_REPLAY=bt1_7_s3-edge_0_z2_5_1_1_0 investigations/s3/dst/run.sh /path/to/blood-dst
S3_EDGE_REPLAY=bt1_7_s3-edge_0_6_0_5_1_1_0 investigations/s3/dst/run.sh /path/to/blood-dst
```

The draws are the planted bug (0 is none), scenario, edge (0 is a completed run), side (0 before, 1 after), ending (0 power loss, 1 stopped process) and power. `z2` stands for two zeros. The runner also accepts `--remote "$host"` in place of a local checkout.

### Defect found and fixed

`s3_create` renames the journal into place and then syncs the directory. If the process died between the two, the next one opened the journal and synced only the file. It could acknowledge a put, and a power loss could then remove the whole journal. A direct probe lost the acknowledged put in 3 of 8 power draws. `s3_recover` now syncs the parent directory too. The journal format and replies are unchanged, but every list, watch and commit pays one more directory sync. Planted bug 6 keeps the old behavior under test. The VM and KVM results above predate this change. On macOS arm64, token `bt1_7_s3-edge_0_z2_5_1_1_0` reproduced “served state was not stable” with the pre-fix journal. The same token passed after the fix. This cut interrupts creation immediately after rename, before creation returns success.

### Limits

- The disk is simulated. This says nothing about real devices, file systems or the host `sync` call.
- One power loss or stop hits the steps under test. The scenarios with a torn tail cut the repair itself, but no case cuts a commit and then also the recovery that follows it.
- I/O errors, short writes and a full disk while the process lives on, damaged data, concurrent writers and other schedules are not covered.
- 16 power draws sample the tears. They do not try every byte offset.
- v0 keeps no receipt for a compaction. Repeating one that was stored answers `ok` and adds an equal record. The floor and values stay the same, and the sweep expects exactly this.

### Verification after the directory sync fix

The [arm64 Mac](dst/arm64.log) and [x86_64 Linux](dst/amd64.log) runs each passed 3,392 simulated cases. That includes 3,264 before/after cuts and 128 controls where the operation ran to completion. The runner exercised all six planted defects separately. Both platforms matched on all 224 fresh-process replay checks, rejected seven invalid sweep tokens and produced the same SHA-256 over the full sweep output, including planted defects. All 5 upstream tests and 12 adapter tests passed on each platform.

With Blood 0.0.28 on PATH the root check and lint passed, along with 17 uncached package tests, the Python fixture regression, store handoff and Mac process replay. The updated worker also passed the original three S4 cases twice each in the [arm64 VMs](dst/arm64-vm.log) and [native x86_64 KVM guests](dst/amd64-vm.log), with 18 cold boots per architecture. Those VM runs cover the original three barriers only. The new directory-rename window and the expanded set of cuts were exercised on the simulated disk.
