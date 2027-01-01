# C8 P1: disk-full and unavailable storage

These tests run the actual lane A provider (Blood state machine plus `io.c`)
through its normal stdin/stdout driver. Run from the repository root on Linux
with Blood, a C compiler, Python 3, util-linux and unprivileged user namespaces.

```sh
sh lanes/A/pressure/run.sh
```

It takes about 30 seconds. Any failed part makes the command exit nonzero. An
unavailable user namespace is a failure, not a skip. Run as an ordinary user.

## Host safety

Everything is built and written under one `mktemp -d` directory, removed on
exit. Real exhaustion happens only on tmpfs
mounts capped at 1 MiB and 18 MiB (later grown to 32 MiB) inside a private user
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
the stock binary without the shim, except the traced retry in the known gap.

## Results

Local run on x86-64 Linux 7.2.5-3-omarchy, Blood 0.0.30 (#b8fdad4c). All passed.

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

## Known gap: retry after a failed fsync

No mutation was acknowledged by the session that saw the error. The next
session is weaker. After a failed WAL fsync the complete entry can still be
readable from the page cache. Recovery reads it, calls fsync once on a new
descriptor and then acknowledges the retry as duplicate. The suite traces this:
one successful fsync and no rewrite of the entry.

On Linux a failed writeback can leave those pages marked clean, and an error
already reported may not be reported again to a new descriptor. That fsync can
then succeed without the entry reaching storage, and a later power loss could
drop an acknowledged write. This applies to delayed ENOSPC (for example thin
provisioning) as well as EIO. The loss itself was not reproduced here: the
trace shows the missing rewrite, and the rest follows from kernel behaviour.

A possible fix in lane A is to rewrite the final complete frame before the
recovery fsync, so its pages are dirty again. That is outside this packet. The
KNOWN GAP case asserts today's behaviour and must change with any fix.
A failed directory fsync after rename deserves the same review.

## Boundaries

* No block-level fault, device removal, hung I/O or power loss was tested here.
  Only tmpfs saw genuine ENOSPC. ext4, XFS and btrfs were not filled, and
  delayed-allocation ENOSPC is modelled only as an fsync error.
* Rotation needs room for a second image. On a full volume near the 16 MiB
  threshold every mutation fails, including delete and compact. Only external
  space recovers it.
* If a data volume is not mounted but its mountpoint is writable, the provider
  starts an empty store there. Keep the bare mountpoint unwritable.
* The API server and other integration callers were not exercised.
* Only x86-64 ran.
