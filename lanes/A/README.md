# A1–A3 persistence

See the [combined A and E review](../../integration/ae/README.md) for subsequent native results on both CPUs and the current integration limits.

Run from the repository root on Linux with Blood, a C compiler and Python 3.

```sh
sh lanes/A/run.sh
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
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
driver's Disk.open, recover, dispatch and deferred close sequence. Keep one
serialized owner per private, already durable directory. A nonblocking exclusive
flock fences other cooperating writers. Never replace the WAL underneath it.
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
  oversized body, 257 large writes followed by log capacity rejection,
  two-key CAS, 64 retained events in eight pages, expiry and relist passed.

## Limits

Process kills and constructed disk prefixes do not simulate device power loss,
storage that lies about flushes, or arbitrary media corruption. An unsynced
proposal may disappear on power failure. The local filesystem must honor
fsync. No arm64 runtime, multi-voter protocol, API/TLS or VM integration was
tested. This increment provides single-key transactions and current snapshots.
Compaction reclaims replay history in memory. It does not rewrite the 16 MiB
WAL or evict receipts. Writes exceeding that cap fail before append. Durable
checkpoint rotation is needed for sustained operation. The driver is a fixture
adapter and uses the v0 string fields, with delete and watch pages as local
extensions.
