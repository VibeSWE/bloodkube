# A1–A3 persistence

See the [combined A and E review](../../integration/ae/README.md) for subsequent native results on both CPUs and the current integration limits.

Run from the repository root on Linux with Blood, a C compiler and Python 3.

```sh
sh lanes/A/run.sh
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
```

The optional migration test uses git archive of local commit d326413 and tar.
It builds the original writer in a temporary package and upgrades its data.

```sh
PYTHONOPTIMIZE=0 python3 lanes/A/upgrade.py
```

For the optional offline cross-build, set ZIG to the absolute Zig 0.14.0 executable.

```sh
CROSS_ARM64=1 ZIG="$HOME/.local/share/mise/installs/zig/0.14.0/zig" sh lanes/A/run.sh
```

Root Blood discovers nested sources. The runner copies the Blood templates without
their .in suffix, the Linux bridge and the unchanged root S3 v0 DTOs into a
temporary package. Only that package grants bk_a_* FFI. The optional Zig driver
translates the target triple and drops unsupported CPU and linker options.
Python orchestrates tests only. Each provider is one dynamically linked Linux
executable with no storage daemon.

## Handoff to B and I2

For a standalone probe with the frozen S3 store input, use an empty directory.

```sh
stage=$(mktemp -d)
sh lanes/A/stage.sh "$stage"
(cd "$stage" && blood build --offline -o provider)
mkdir "$stage/data"
"$stage/provider" "$stage/data" < investigations/s3/inputs/store.json
```

The driver accepts one JSON array (up to 1 MiB), emits one Reply per line and
acknowledges each command independently. For in-process integration use the
driver's Disk.open (directory), Disk.wal, recover, dispatch and deferred close
sequence. Pass both descriptors to dispatch. Keep one serialized owner per
private, already durable directory. Nonblocking exclusive flocks on the directory
and current file fence cooperating writers across inode replacement. Reserve
store.wal and store.wal.next for this owner.
Close and recover on any Fault. Retry an uncertain mutation with identical
content and request ID. A conflict needs a fresh read and new ID.

* A1 stores little-endian u64 body length, CRC32C of those eight bytes,
  CRC32C of the body (both u32), then a JSON Entry of 1–65536 bytes. The
  directory is synced on open. A short header or body at EOF is trimmed.
  Bad checksums, invalid lengths, broken index/term order and invalid replay
  fail closed. Recovery syncs before exposing any complete uncertain tail.
* A2 specializes Raft to fixed membership of one. The file lock gives exclusive
  leadership. The first entry of a new session persists its term and implicit
  self-vote together. A complete synced current-term entry is a majority of
  one, so no separate commit marker is needed. Append and fsync precede
  application and reply. I/O failure poisons the session. Replay rebuilds
  receipts, live versions and the watch window. Successful put/delete CAS
  compares the key revision (zero for absent) and advances the global revision
  once. Explicit compaction advances log index only. Receipts survive deletion
  and compaction. Rejected requests have no durable effect.
* A3 list returns owned current rows plus a global cursor. Use events for
  structured values. The outcome string is for S3 compatibility. Resume watch
  strictly after the last consumed cursor. Pull at most eight events per call,
  including tombstones. No per-client queue is allocated. The last 64 changes
  survive unless explicitly compacted further. Floor equality is valid.
  Below it, discard the old snapshot, list again and resume from that cursor.
  Future cursors are invalid. Mutation reply cursors can include unrelated
  changes, so never substitute one for a watch cursor.

## Retry window and client handoff

The provider keeps the last 1,024 successful mutations in commit order.
Compaction counts as a commit even though it does not advance the watch cursor.
Reads, rejected proposals and duplicate deliveries do not consume slots.

* Before a new write, read the current epoch with the read-only operation
  `{"op":"epoch","request":"","key":"","revision":0,"value":""}`.
  Cache its decimal outcome.value. The epoch is the committed log index
  divided by 1,024, rounded down. Never derive it from a resource revision.
* In epoch zero use the original v0 put, delete and compact operations.
  In later epochs append @ and the epoch to the operation, e.g. `put@1`,
  `delete@1` or `compact@1`. Choose a unique request ID within each epoch.
  These scoped operations and the epoch read are lane extensions.
* On an unknown outcome resend the exact command, including the original
  epoch. A retained match returns duplicate and the original revision. Changed
  content for the same retained ID returns invalid. A future epoch is invalid.
* Once an epoch closes, a missing receipt from it returns stale with the
  current epoch in value and no durable change. This includes new unscoped
  writes after the first 1,024 commits. Unscoped clients must upgrade.
  A stale response alone cannot establish whether an old write committed.
  Reconcile against current state before issuing any new intent. Never
  automatically retag an uncertain write with the new epoch.

The store checks receipts before epoch freshness. Because a whole epoch fits
in the window, an evicted ID always belongs to a closed epoch. Even a create
retried after deletion cannot silently execute again.

## Automatic checkpoint rotation

Before an accepted proposal would take the active WAL past 16 MiB, the writer
serializes the last committed term and index, global revision, compaction floor,
live rows, retained watch events and the bounded receipt window. Each
receipt keeps SHA-256 of the decimal epoch, colon and raw ID, the result
revision and SHA-256 of the Blood JSON encoding
of the S3 v0 command. Keep that encoding stable for retries across upgrades.

The new file starts with the little-endian u64 marker 0x314b434150414b42,
then one length-bounded CRC32C frame holding the v2 checkpoint. Normal proposal
frames follow it. Legacy files begin directly with proposals and upgrade on
first rotation. V1 checkpoints store raw IDs in commit order. Recovery
hashes the newest window as epoch zero and replays any legacy suffix.
Upgrading a large v1 image may temporarily require memory for the original
image. Older providers cannot read v2 checkpoints or scoped commands.

1. Write and fsync store.wal.next in the same directory while holding both locks.
2. Atomically rename it over store.wal, fsync the directory, then switch the
   open descriptor to the locked replacement. The old and new images represent
   the same committed prefix. A crash before rename may leave a temporary file.
   Recovery ignores it and the next rotation removes it.
3. Append and sync the triggering proposal as usual. Recovery validates the
   checkpoint before replaying the suffix. A recognized incomplete checkpoint
   fails closed. Partial proposal repair is relative to the end of the image.
   Rotation itself advances neither revision nor watch floor.

## Local evidence

Linux x86_64, blood 0.0.28 (#acd77d33, store vintage #0a10e4f8).
Lane check passed and 2/2 uncached Blood tests passed. Root check passed
and 10/10 uncached root tests passed. Native x86-64 and cross-built AArch64
ELF files were produced. Only x86-64 ran.

* Frozen investigations/s3 v0 store fixture passed all seven outcomes, including
  value, effect, retry and version, with a separate process for each input.
* Synthetic create, update, compact, delete and UTF-8 recreate sequence passed
  570 strict byte-prefix cuts. Each restart checked list and watch state,
  exact repaired WAL bytes and a retry restoring the full next prefix.
* The temporary fault build adds hooks to the real write path. Five operations
  each passed SIGKILL before write, halfway through write, after write, after
  sync, after application and after stdout acknowledgement. All 30 restarts
  and five simulated sync errors checked the prior acknowledged prefix,
  receipt retry and final bytes with the ordinary provider. Only the post-ack
  cut emitted success. A complete unsynced write remained visible on this host.
* Synthetic corruption, reordered frame, lock contention, changed request,
  oversized body, two-key CAS, 64 retained events in eight pages, expiry and relist passed.
* Synthetic hot-key writes crossed two real 16 MiB thresholds. The fixture
  checks a cold row, tombstone, explicit floor, duplicate and mismatched
  requests, stale CAS, subsequent automatic compaction and restart at revision
  522 after another write in the same process. The first rotation reduced
  the file to less than a quarter of its prior size including the triggering
  write. Damaged checkpoint headers and bodies failed without repair.
  Five partial suffix cases recovered the checkpoint and reproduced identical bytes on retry.
* A separate rotation matrix exercises 13 SIGKILL restarts and seven injected
  failures during replacement and the first append. Every case reopens with
  the ordinary binary and checks the snapshot, replay, receipts and retry.
* The synthetic receipt fixture crosses two epoch boundaries, injects three
  crashes at first eviction, retries a deleted create, and checks the oldest
  retained and newest expired IDs after rotation. The v2 checkpoint contains
  exactly 1,024 fixed-size ID hashes and the serialized receipt array is below
  220,000 bytes in this fixture.
* The optional upgrade test checks 1,030 legacy WAL commits and 1,290 total
  commits in a v1 checkpoint plus suffix, including a scoped write and restart.

## VM power cuts

Run from the root with access to /dev/kvm, native QEMU, mkfs.ext4, cpio,
ldd, Python 3 and a static C toolchain for the guest init. Supply a local
x86-64 kernel with initramfs, devtmpfs, serial console, virtio PCI/block
and ext4 built in. The default is the kernel used below.

On arm64 the [C10 fixture](../../integration/c/C10-C11.md) uses native
KVM with the virt machine, ttyAMA0, virtio MMIO and the running kernel
by default. Supply KERNEL_RELEASE for paths outside the modules tree.
Install kmod and matching drivers. VIRTIO_MMIO_MODULE selects one explicit
module when all other drivers are built in. Only amd64 has run locally.

```sh
KERNEL=/usr/lib/modules/7.2.11-arch1-1/vmlinuz bash lanes/A/power/run.sh
```

The runner builds offline in a temporary directory. No host mounts, host
block devices, network interfaces or external services are used. The test
build adds serial cut markers to a staged copy of the Linux I/O bridge.
The initial acknowledged commands, post-ack cuts and all recovery probes
use the ordinary Blood provider. The C init runs only as guest PID 1.

Each synthetic fixture starts with a private 64 MiB ext4 image. The rotation
fixture seeds 257 real provider writes with large request IDs to reach the
normal 16 MiB threshold. In each fresh VM the provider acknowledges create,
delete and compact before the target write. QEMU receives SIGKILL at a
serial marker. A test-only NBD server on a private Unix socket retains
writes through the last completed FLUSH and drops its volatile overlay.
Each recovery boots another VM from just the retained bytes. The harness
requires the ext4 recovery flag on the interrupted image, mounts it with
the guest kernel and checks the WAL header before opening the provider.
It then checks the snapshot, compaction floor, tombstone, watch sequence,
duplicate receipts and exactly one revision advance after retry.

Local run on x86-64 Linux 7.2.5-3-omarchy, QEMU 11.1.1 KVM, guest Linux
7.2.11-arch1-1, Blood 0.0.30 (#325abf0a). All 18 VM cuts and 18 recovery boots passed.

| Synthetic cut | Runs | Target retry observed |
| --- | ---: | --- |
| Synced partial frame, append and rotation | 2 | ok |
| Complete write before fsync, append and rotation | 2 | ok |
| Forced writeback without a flush, append and rotation | 2 | ok, one volatile write lost in each run |
| WAL fsync before acknowledgement, append and rotation | 2 | duplicate |
| Acknowledgement, append and rotation | 2 | duplicate |
| Checkpoint written, synced, renamed, directory synced | 4 | ok |
| EIO, reopen, acknowledged duplicate, power loss | 2 | duplicate |
| Same with rewrite disabled in the fixture | 2 | ok (expected loss) |

The EIO cases place the target frame in a sparse initramfs file at WAL EOF
instead of writing it to ext4. The first process reports a synthetic sync
failure. A new process in the same VM reads that frame through the test
overlay and replies duplicate. Power loss discards the overlay. With the
rewrite disabled, the stock provider needs to apply the request again.
With recovery enabled the receipt and mutation survive both cuts. This
models clean cached data after failed writeback. It cannot establish the
frequency of that failure on a physical device.

The synced partial frame deliberately forces a torn suffix onto stable
storage. The writeback case uses sync_file_range and requires at least one
pending device write. For an ordinary unsynced write either complete or
absent is legal. A rename before directory sync may expose either valid
image. After directory sync the v2 header is required.

## Limits

The VM cuts lose guest RAM and simulated device cache contents. Physical
power removal, devices that lie about flushes, reordered or partially
persisted cache contents and arbitrary media corruption remain untested. An unsynced
proposal may disappear on power failure. The local filesystem must honor
fsync. No arm64 runtime, multi-voter protocol, API/TLS or full-node integration was
tested. This increment provides single-key transactions and current snapshots.
The active suffix is bounded independently of the checkpoint. Rotation is
synchronous and holds the image in memory. Budget disk space for both files.
Live rows can still grow independently of the receipt window. A serialized image above 256 MiB fails rotation before replacement.
The driver is a fixture adapter and uses the v0 string fields, with the local extensions described above.
