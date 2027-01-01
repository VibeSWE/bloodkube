# Streaming logs

`stream.c` keeps a container's stdout and stderr in `logs/` inside the Pod
slot. It needs only libc, Linux 3.15 or later and a local filesystem that
supports `RENAME_NOREPLACE`. Its four functions are declared in `stream.h`.
Every failure prints one line to stderr and exits with status 1.

## Writer

Call `stream_open` once per generation, `stream_write` for each pipe read,
then `stream_close` after both pipes reach EOF and the process is reaped.
Writes never touch the caller's stdout.

| Argument | Accepted range |
| --- | --- |
| `generation` | 1 or more, never below the newest retained one |
| `segment_bytes` | 256 to 1073741824 |
| `segments` | 2 to 4096 |

The two limits cover all generations together. `logs/` holds at most
`segments` segment files and `segment_bytes * segments` bytes, including
headers, at every instant. Lower limits apply at the next open. The sum
excludes the 8-byte `writer` file, directory metadata, block rounding and
protected entries. A reader can also pin up to two evicted segments until
it moves on. At least 64 KiB per segment is sensible outside tests.

The oldest segment goes first. A noisy generation can therefore evict all
earlier ones, then its own beginning.

A full disk or other write error removes the partial record and exits the
writer. Opening a generation that crashed continues it in a new segment.
Opening a completed or older generation fails.

The writer holds a process-owned `fcntl` lock. It is not inherited across
fork, and the kernel drops it when the writer dies. Do not open and close
`logs/writer` elsewhere in the writer process, as that releases the lock.
Only the process that called `stream_open` may write or close.

## Replay

`stream_replay` copies channel 1 to stdout and channel 2 to stderr, in the
order `stream_write` was called. Run it in a separate process.

- Without `follow`, it stops at about the size present on entry. It returns
  even while the container keeps writing.
- With `follow`, it returns once the generation is complete, its writer has
  died, or a newer generation has opened. It exits 1 if stdout hangs up.
- A generation with no segments left fails with `was evicted`. One newer
  than any opened fails with `does not exist`.
- A partly evicted generation replays its retained suffix without a notice,
  since stderr belongs to the container.
- If rotation overtakes the reader, it fails with `was evicted during
  replay` after the bytes already copied. It never skips a gap silently.
  This can also hit a plain replay of a container writing very fast, since
  replay begins with the next segment due for eviction. Retry or raise the
  budget.

## Format

Segments are named `GENERATION-NUMBER` and use host byte order. Each has a
24-byte header (`BKDLOG1\n`, generation, number), then records of a 32-bit
kind, a 32-bit size and the payload. Kinds 1 and 2 are output of at most
65536 bytes, 3 completes the generation, and 4 seals a rotated segment.

Rotation evicts first, publishes the new segment by renaming `pending`, then
seals the old one. Hence a sealed segment whose successor is missing means
eviction, and a torn tail is the end of data once the writer is gone.

## Protected entries

Eviction removes only regular files with a canonical name and a matching
header, or a canonical name and no contents. Everything else in `logs/` is
left alone and not counted, except `pending` and `writer`, which are
reserved. A symlinked `logs` is refused. The slot must be private: this does
not defend against the same user swapping files concurrently.

## Durability

Written data survives a process crash. Only `stream_close` syncs, and only
the last segment and the directory, so power loss can lose or damage recent
segments. Replay reports a malformed record as `corrupt log record`.
