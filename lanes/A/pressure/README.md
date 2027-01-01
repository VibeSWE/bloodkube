# Disk-full and unavailable storage

These tests run the actual lane A provider (Blood state machine plus `io.c`)
through its normal stdin/stdout driver. Run from the repository root on Linux
with Blood, a C compiler, Python 3, util-linux and unprivileged user namespaces.

```sh
sh lanes/A/pressure/run.sh
```

Any failed part makes the command exit nonzero. An
unavailable user namespace is a failure, not a skip. Run as an ordinary user.

## Host safety

Everything is built and written under one `mktemp -d` directory, removed on
exit. Real exhaustion happens only on tmpfs
mounts capped at 1 MiB and 18 MiB (resized to 32 MiB and then 24 MiB) inside a private user
and mount namespace. The fill helper asserts that its target is that capped
mount. No sudo, host mount, block device, network or external service is used.
The UID 0 inside the namespace maps to the calling user.

## What is real and what is injected

| Part | Mechanism | Provider |
| --- | --- | --- |
| volume | Genuine kernel ENOSPC, inode exhaustion and EROFS on tmpfs | stock |
| unavailable | Missing path, file modes, symlink, `/dev/full` for replies (append part) | stock |
| append, rotation | `fault.c` LD_PRELOAD shim returns ENOSPC, EDQUOT or EIO from one chosen call. A short write really writes half | stock |
| append, poison case | Same shim | Same sources. The disposable fixture driver continues after a Fault |

The shim only touches `store.wal`, `store.wal.next` and directory descriptors.
Each injected case asserts that the fault fired. Recovery checks and retries run
the stock binary without the shim, except the traced recovery retries.

## Results

Local run on x86-64 Linux 7.2.5-3-omarchy, Blood 0.0.30 (#325abf0a). All passed.

* **Append, 9 cases.** Failed write, short write or failed fsync, each with
  three errnos, on the second of three mutations. Only the first was
  acknowledged and the third was never attempted. Reopening showed the exact
  acknowledged prefix, plus the complete unacknowledged entry after an fsync
  error. Retries returned duplicate or ok as appropriate.
* **Recovery, 24 cases.** Failed open, directory fsync, each read, tail trim
  and recovery fsync produced no reply of any kind. No complete entry was lost.
* **Poison, 9 cases.** After one transient error, every later list, watch,
  epoch, duplicate and mutation returned Fault with no further store I/O, until
  reopen.
* **Rotation, 30 cases plus 3 repeats.** Failed create, write, short write,
  fsync, rename, cleanup, directory fsync and first append each left a complete
  old or new image. Retry reproduced the control bytes exactly. A temporary
  file left by failed cleanup was ignored and then removed.
* **Genuine ENOSPC, 13 appends and 3 rotations.** While still full, the store
  reopened, trimmed the torn tail, served list and watch, and recognized
  duplicates. Repeated attempts leaked no space. Writes resumed once space
  returned.
* **Unavailable storage.** Missing, unreadable, read-only, symlinked and
  write-protected empty directories failed closed and recovered when restored.
* **Reply device full.** The mutation was durable, the process failed, and the
  retry returned duplicate.

Negative controls were run by hand on private copies. Ignoring the append
fsync result, ignoring the write result, and removing the poison flag each
made this suite fail.

## Recovery after failed writeback

A failed fsync may leave the last proposal readable in clean cache pages.
The provider poisons the session before it attempts any append. There can
be at most one uncertain proposal. On reopen under the exclusive lock,
recovery validates the chain, truncates any incomplete suffix and rewrites
the last complete proposal in place from its original JSON bytes and validated
header fields. Checkpoint bytes are never treated as proposals. A full write
and successful fsync are required before any read, duplicate or new proposal.
Every restart with a proposal now writes at most 65,552 bytes and can advance
the WAL mtime even with no logical change.

For ENOSPC, EDQUOT and EIO the tests follow a failed append sync with two
failed rewrites, a failed recovery sync and a short rewrite. All 12 reopen
attempts return no result. The next retry must show rewrite then sync and
return duplicate with identical WAL bytes. Six more directory sync errors
after failed checkpoint publication block startup until the directory barrier
succeeds. The old and new images represent the same committed prefix.

See the [power-cut fixture](../README.md#vm-power-cuts) for the synthetic
clean-cache overlay and its fsync-only negative control.

## C11 sustained pressure

The same runner now exercises one 24 MiB tmpfs store through five inode
changes. Each batch writes 15 distinct values to a hot key and compacts
history. On each rotation the test fills the remaining space and requires
three failed appends to leave the exact acknowledged prefix intact. It
then releases space and continues on that store. It checks the epoch change,
rejection of an old retry, recognition of a recent retry and watch expiry.
The bounded seed adapts to 4, 16 and 64 KiB pages. Only 4 KiB ran locally.

[amd64 log](../../../integration/c/evidence/c10/amd64.pressure.log) records
1,392 committed commands, 1,305 revisions, 15 failed appends and five
checkpoint replacements. Peak size is sampled at batch boundaries. The
maximum size immediately after a rotation batch was 1,215,848 bytes.

## Boundaries

* No block-level fault, device removal, hung I/O or power loss was tested here.
  Only tmpfs saw genuine ENOSPC. ext4, XFS and btrfs were not filled, and
  delayed-allocation ENOSPC is modelled only as an fsync error.
* Rotation needs room for a second image. On a full volume near the 16 MiB
  threshold every mutation fails, including delete and compact. Only external
  space recovers it.
* If a data volume is not mounted but its mountpoint is writable, the provider
  starts an empty store there. Use the [installed service guard](../../F/ops/README.md) and keep the bare mountpoint unwritable.
* The API server and other integration callers were not exercised.
* Only x86-64 ran.
