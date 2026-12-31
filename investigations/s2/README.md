# S2 Linux OCI lifetime fixture v0

**Full acceptance blocked.** Native Linux arm64 demonstrated worker interruption
and recovery in user, mount and PID namespaces. This host supplied no delegated
test cgroup. The budget path compiled only. Linux amd64 remains untested.
No simulator, service manager, external runtime, Blean or DST participated.

## Reproduce from the repository root

```sh
investigations/s2/run.sh --lifetime-only
investigations/s2/run.sh
blood check
blood test
```

Use an unprivileged account and executable scratch filesystem. The first
command explicitly excludes budgeting and returned 0. The second also ran
the lifetime assertions, printed `BLOCKED budget: S2_TEST_LEAF unset` and
returned 77. Any other failure stops the script. Root checks passed with
one existing test. The independent package is staged in a private temporary
directory because its Linux FFI needs its own manifest and generated header.
The runner calls `blood load .`, `blood check`, `blood test -k s2` (1/1)
and `blood build --offline -o s2`. Its trap removes the snapshot, build
and scratch tree. Run through the script to generate the header first.

### Packaging and observed target

Blood 0.0.28 (#cfa97bf2, store vintage #b6a0044a), native Linux
aarch64-unknown-linux-gnu, kernel 7.3.0-11-1-ARCH. Blood warned of a known
Clang 23.1.5 loop-vectorization miscompile at -O2/-O3. This was a default
build. Recheck optimized builds with a fixed compiler. The anchor linked
libc.so.6 (glibc 2.43) and ld-linux-aarch64.so.1. The probe uses raw Linux
syscalls. Build inputs were Python 3.14.10, GCC 16.1.1 and GNU ld 2.46.0.

In scratch with pack.py and probe.S, `python3 pack.py` builds a stripped
static ELF, checks its machine and emits image.tar and image.h. The layout
has one platform, one uncompressed USTAR layer and one entrypoint. Times,
owners, order and JSON encoding are fixed. The runner compared two builds
byte for byte and checked the entire layout occurs in the executable before
removing the loose image, header and probe. Observed arm64 SHA-256 values:

- Manifest `9f8b48433262e751cf4059a6eb652700d4bbca6ff9b4eae83e42ac68fcc92374`
- Layout `54fb8d390350c9a8018b5d33170c06158df6527b4f159df735dc74b72470cc3c`

The packer follows descriptors and checks blob sizes, hashes, diff ID and
entrypoint against the locally built ELF. The binding uses the resolved
byte range to materialize /probe inside a fresh root. This specializes
extraction to this trusted fixture. Arbitrary images, hostile input,
network isolation and production sandbox security are outside this test.

### Native regression and observed trace

The Blood anchor starts exactly one direct child with clone. A pipe gates
exec until the anchor maps only its own UID/GID and optionally verifies
placement. The child checks namespace PID 1 and mapped UID 0, makes mount
propagation private, chroots and execs. No network operations occur.
Each subsequent gate releases one record. Blood accumulates actual stdout
without line delimiters and writes a snapshot before each observation.
Only the first worker, a private child re-exec of /proc/self/exe, receives
SIGKILL after replying. The anchor verifies its wait status before releasing B.

| Expected | Observed in one full invocation |
| --- | --- |
| Initial live attempt | Anchor 2051188, probe 2051189, worker 2051190 read pod/2, A, running |
| Worker reaped, same probe live | SIGKILL confirmed, B from probe 2051189 during outage |
| Old attempt cannot observe current logs | Worker 2051191 requested pod/1 and got stale |
| Fresh reader recovers identity and history | Worker 2051192 read pod/2, 2051189, AB, running |
| Same child exits 37, all bytes retained | C, EOF, waitpid 37, worker 2051193 read pod/2, 2051189, ABC, 37 |
| Cleanup | All workers and probe reaped, root removed, scratch discarded |
| Budget and empty leaf after reap | Blocked, no delegated test leaf |

The private pipe has one probe writer. Nonblocking waitpid confirms the
direct child is still live at A and B. The probe has no fork path. No
signal targets a recovered numeric PID. The pure Blood regression covers
exact attempt matching, including prefix and delimiter confusion.

### Budget blocker and dedicated VM follow-up

Read-only reproducer on this host:

```sh
p=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
cat "$p/cgroup.controllers"              # cpu memory pids
wc -c < "$p/cgroup.subtree_control"      # 0
test -n "${S2_TEST_LEAF:-}"              # status 1
```

The current agent scope is writable but has no enabled child controllers.
It is not an assigned disposable test leaf. No host controller, limit,
service or network setting was changed.

On each dedicated VM, supply an already delegated, exclusive, empty cgroup
v2 domain leaf with pids.max equal to 1 and migration permission from the
runner's cgroup. Keep the anchor outside the leaf. With its absolute path
in S2_TEST_LEAF, run `investigations/s2/run.sh`. Only the gated probe is
moved by writing its PID to cgroup.procs. Require the single matching PID,
pids.current = 1, the same interruption assertions and an empty cgroup.procs
after wait. The fixture leaves the pre-existing leaf with its owner.

- Linux arm64: repeat with that delegation, compare digests under the same
  toolchain and retain the budgeted trace. Recheck the S1 combined binary.
- Linux amd64: build natively with the x86_64 syscall branch, check ELF
  machine 62, record both new digests and linkage, then run both modes
  and repeat in the combined binary. No cross-build result is claimed.

### S1 handoff

Keep the long-lived anchor as sole owner of child handles, stdout and wait
status. Restart the reader independently. S1 can merge the Linux Link and
s2_* grant from this manifest, stage image.h beside native.c per target
and route both roles through its own entry point. Replace the fixture's
hardcoded worker argv in s2_worker when adding a role prefix. The current
binding is single-use, process-global and fail-fast. Keep clone and child
setup in an isolated single-threaded anchor when integrating.

Fixture v0 reads `snapshot` with a requested `pod/attempt` and returns
`pod/attempt|hostPID|log|running`, the same record with numeric exit,
or `stale`. Repeated reads have no effect. Only the anchor advances state.
Readers run between writes. This tests worker recovery only, with no
concurrent snapshot updates, durable restart of the anchor or PID reuse.

For S1 and D, expose Start(uid, attempt, manifestDigest, delegatedLeaf),
Observe(uid, attempt, byteOffset) and Reap(handle). Deduplicate Start by
attempt, retain a pidfd in the anchor and return a stable opaque handle,
log suffix, next offset and terminal status. Fence stale mutations inside
the anchor. Replace the trusted snapshot reader with authenticated IPC
and atomic persistence before testing concurrent readers or anchor loss.
