# Archive retention

Each completed or interrupted generation leaves one `exit-GENERATION` file
in its slot, holding the checkpoint record and its captured stdout. Two
limits apply to every slot independently:

| Environment variable | Default | Accepted range |
| --- | --- | --- |
| `BKD_HISTORY_MAX_COUNT` | 32 records | 1 to 4096 |
| `BKD_HISTORY_MAX_BYTES` | 65536 bytes | 4096 to 16777216 |

Values are plain decimal integers without a sign, spaces or leading zeros.
An invalid value stops the anchor before it changes the slot. Managed Pods
inherit the manager's environment, so the limits apply per Pod and change
only on manager restart. The manager also validates both values before creating Pod cgroups.

The byte limit sums serialized file sizes, not allocated disk blocks. A
record is always under 4096 bytes, so the newest one always fits.

## Collection

Collection runs after every archive step, including the one repeated when a
slot restarts from its checkpoint:

1. Link the new archive and sync the directory.
2. Sort recognized archives by generation number, newest first.
3. Keep records until the next one would exceed either limit.
4. Remove that record and everything older, oldest first, then sync again.

Retained history has no gaps caused by collection. Usage can exceed a limit
by one record between steps 1 and 4. If the anchor dies partway through, the
next archive step finishes the job. Replaying a terminal checkpoint under the
same limits changes nothing. Lower limits take effect on the next archive
step or restart. Raising them does not restore removed records.

Collection never touches `checkpoint` or `journal`, so current logs remain
readable.

## Entries left alone

These do not count toward the limits and are never removed:

- names other than `exit-` plus a canonical positive 64-bit number
- symlinks, directories, FIFOs and other non-regular files
- files of 4096 bytes or more
- files that do not begin with a record for the generation in their name
- archives newer than the current checkpoint

The last case indicates inconsistent state. If the slot later reaches that
generation, the existing exclusive link check fails on differing content.
A symlink at the current generation also fails closed. Operators must clear
protected entries by hand, and they can push disk use past the byte limit.

The slot directory must be private and is protected by the anchor's lock.
Collection does not defend against another process with the same user
replacing files while it runs.

## Test

`retention.py` runs from the lane runner's temporary package directory after
the worker is built, like `recovery.py`. It uses the real worker to cover both
limits, defaults, numeric order, replay, invalid settings and protected
entries. It simulates a partial sweep by restoring an old archive. The multi.py test covers the managed count limit. Neither test covers power loss.
