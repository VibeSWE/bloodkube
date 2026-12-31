# S2 Linux OCI lifetime fixture v0

**Linux arm64 and amd64 passed in diskless KVM guests.** The arm64 host run
covered the same interruption and recovery without a delegated leaf.
The combined S1 binary remains untested.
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

### Linux arm64 VM result

Run with absolute paths to local inputs on an arm64 KVM host with cpio,
a compatible glibc and a kernel with built-in initramfs and PL011 support.

```sh
QEMU=/path/to/qemu-system-aarch64 QEMU_LIB=/path/to/qemu/libs \
BUSYBOX=/path/to/static/busybox KERNEL=/boot/vmlinuz-linux-aurora \
investigations/s2/vm.sh
```

QEMU_LIB is optional for a system QEMU. Tested with QEMU 11.1.3,
BusyBox 1.36.1-4 and kernel 7.3.0-11-1-ARCH. This runner builds the
same Blood entry point and embeds the same arm64 manifest listed above.
Guest init prepares a private v2 subtree, sets the probe leaf limit,
delegates migration and drops to UID/GID 1000 before executing /s2.
No host mounts, disks or network devices are attached. BusyBox handles
guest boot and teardown only. The first two boot attempts exposed missing
BusyBox applet links and the guest loader's /usr/lib search path. Both
were corrected in the initramfs recipe.

Observed serial trace, abbreviated:

```text
uid=1000(tester) gid=1000(tester) groups=1000(tester)
0::/test/anchor
budget verified: pid=76 pids.current=1 pids.max=1
anchor=73 probe=76
probe=76 stdout=A
worker=77 reaped SIGKILL
probe=76 stdout=B
worker=78 request=pod/1 reply=stale
worker=79 request=pod/2 reply=pod/2|76|AB|running
probe=76 stdout=C
reaped probe=76 status=37
worker=80 request=pod/2 reply=pod/2|76|ABC|37
S2_VM_PASS
```

The runner requires the guest success marker after checking root removal,
empty membership, pids.current = 0 and successful removal of both leaves
and their parent. The test verifies placement and the configured limit.
It does not attempt an over-limit fork.

### Linux amd64 VM result

Two fresh native builds and boots passed on ajs-mini-pc-02. Each used a
temporary copy of the S2 sources, UID 1000 and the same diskless guest
setup. The runner selects the PC machine, ttyS0 and x86_64 loader on
this architecture. Use absolute paths to a static x86_64 BusyBox with
setuidgid and a readable local kernel.

```sh
QEMU=/usr/bin/qemu-system-x86_64 BUSYBOX=/path/to/static/busybox \
KERNEL=/usr/lib/modules/7.2.5-3-omarchy/vmlinuz investigations/s2/vm.sh
```

Blood 0.0.28 (#de7e0ab5, store vintage #b6a0044a), x86_64-pc-linux-gnu,
GCC 16.2.1, glibc 2.44, libc.so.6 and /lib64/ld-linux-x86-64.so.2.
The default build warned about Clang 23.1.3 loop vectorization at -O2/-O3.
QEMU 11.1.2, BusyBox 1.36.1-4 and Linux 7.2.5-3-omarchy. Both builds
passed the ELF machine 62 check, focused Blood test and embedding check.
Both produced these SHA-256 digests:

- Manifest `2513ce76e19eb4721563a8e2d6704af05a4e5e2868e9417f50833dce99818fce`
- Layout `a247bdfa018c42d1d2a947888569a5467f1e1dbd246236e4bbb22a36e5a0f104`

Observed serial trace, abbreviated:

```text
uid=1000(tester) gid=1000(tester) groups=1000(tester)
0::/test/anchor
budget verified: pid=75 pids.current=1 pids.max=1
anchor=72 probe=75
probe=75 stdout=A
worker=76 request=pod/2 reply=pod/2|75|A|running
worker=76 reaped SIGKILL
probe=75 stdout=B
worker=77 request=pod/1 reply=stale
worker=78 request=pod/2 reply=pod/2|75|AB|running
probe=75 stdout=C
reaped probe=75 status=37
worker=79 request=pod/2 reply=pod/2|75|ABC|37
S2_VM_PASS
```

### Direct arm64 host budget blocker and follow-up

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

Repeat the budgeted VM run on both targets with the S1 combined binary.
Pin compiler revisions in the build manifests. The two native Blood builds
share a version and store vintage but have different revisions.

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
