# D · Worker and volumes

The [D/E integration review](../../integration/de/README.md) covers the updated driver, controlled interruption and both native targets. The observations below describe the original standalone investigation.

From the repository root, run as an unprivileged Linux user with Blood,
a C compiler with static libc for the test application, Python 3.12+,
procfs, user namespaces and a recent Linux kernel with openat2 and pidfds.
Install libarchive with gzip and zstd, json-c and OpenSSL libcrypto with
their development headers. The worker is one executable linked to these
system libraries. It is not a static distribution. The multi-Pod
test also requires a user systemd manager with delegated cgroup v2 cpu,
memory and pids controllers. Missing delegation fails the test.

```sh
lanes/D/run.sh
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
```

The runner stages an independent package under mktemp and removes it on
exit. Use only that private disposable state directory for the executable.
The anchor owns its working directory and sweeps known paths there. The
runner copies S2 pack.py and probe.S unchanged and stages the shared Blood
DTOs with a namespace substitution. Python is used at build and test time.
The offline build embeds the entire architecture-specific OCI archive in
one executable. No registry, runtime daemon or external service is needed.

To keep a tested binary, use `lanes/D/run.sh --output /absolute/new/path`
in place of the first command. The runner exports it only after all tests
pass and refuses to overwrite an existing path.

## Managed Pods

The combined executable exposes this mode as `bloodkube runtime manage`.
Run `integration/run managed` for the [ARM64 follow-up](../../integration/q/reconciliation/README.md).
The managed mode uses local probes. Routed workloads continue through F and E.
The commands below use the standalone lane executable.

Budgets, probe policies, OOM recovery and archive retention work in both
executables. These gaps remain in the combined one.

* **OCI images.** The importer needs libarchive, json-c and libcrypto, and the
  combined offline executable must load only libc. A Pod with image.json gets
  imageError there.
* **`logs UID/ATTEMPT GENERATION` and `follow`.** The combined entry point does
  not route them yet.
* **API-created Pods.** The routed path runs the embedded fixture without a
  cgroup budget, configurable probes or OOM reporting.

The single binary has a managed mode separate from the original S3 replay.
Use a private state directory with a pods.json array like this one.

```json
[
  {"uid":"alpha","pids":24,"memoryMiB":96,"cpuMillis":250},
  {"uid":"beta","pids":32,"memoryMiB":128,"cpuMillis":500}
]
```

With the built binary in that directory, run the manager in a fresh
delegated user scope. The integration test in multi.py runs this sequence
automatically from the temporary build.

```sh
systemd-run --user --scope --quiet --unit="bkd-$(cat /proc/sys/kernel/random/uuid)" \
  -p Delegate=yes ./worker manage
```

Send one S3 v0 assignment or exit per line on stdin. Keep the stream open
to keep Pods running. For example, the last event here stops only alpha.

```jsonl
{"op":"assign","uid":"alpha","attempt":1,"node":"n1","revision":1}
{"op":"assign","uid":"beta","attempt":1,"node":"n1","revision":2}
{"op":"exit","uid":"alpha","attempt":1,"node":"n1","revision":3}
```

The manager routes requests in order and returns one JSON result per
line. Pod lifetimes and probes overlap. An unknown UID returns unknownPod.
A disconnected anchor returns unavailable. These two transport results
are local extensions. EOF retires active attempts, reaps anchors and
removes the Pod cgroups. Each pod-UID directory retains its own claim,
checkpoint and history. Read current logs from that directory with
`../worker logs UID/ATTEMPT`. A terminal attempt stays terminal on replay.
Send a higher attempt to start again. An interrupted checkpoint retries
automatically under a fresh generation without a new assignment.

Budgets are fixed at startup for 1–64 distinct UIDs of 1–63 lowercase
ASCII letters, digits or hyphens. The manager moves itself under manager/
before enabling subtree controllers. It creates one sibling leaf per UID,
writes and reads back pids.max, memory.max and cpu.max, and enables
memory.oom.group. CPU uses millicores and a 100 ms period. The anchor
enters its leaf before executing the Blood runtime. Budgets include the
anchor, namespace init, worker, probe helpers and exec children. Reserve
headroom for those processes. The manager refuses to start outside a
bkd-*.scope and has no unbudgeted fallback. The original no-argument
fixture remains independent of cgroup delegation.

## Running an offline OCI application

Before starting the manager, create a private `pod-alpha` directory beside
`pods.json`. Add `pod-alpha/image.json` with these five required fields.
Replace the example layout with a trusted, immutable local OCI directory
containing `oci-layout`, `index.json` and `blobs/sha256`.

```json
{
  "layout": "/absolute/path/to/layout",
  "entrypoint": [],
  "args": [],
  "segmentBytes": 65536,
  "segments": 8
}
```

Use an absolute path visible to the unprivileged manager. The manager
reads the selection at anchor startup. Keep it stable across recovery.
Without image.json the slot uses the original embedded S2 test workload.
With the file present the worker verifies and unpacks the selected image
on each launch. It executes the image's Entrypoint and Cmd by default.
To replace only Cmd, set args. To replace the executable, set entrypoint
and supply any desired args explicitly. Arrays pass literal arguments.
See [OCI provider](OCI.md) for supported layers and metadata.

The application runs as PID 1 and mapped root in private user, mount, PID
and network namespaces. A disposable tmpfs holds the root filesystem and
counts against the Pod's memory budget. Only the claim mounted at /data
persists application writes. Stdin is /dev/null. The application has
no configured network, procfs, device filesystem or DNS. This path
does not run the S2 probe command or inject the S2 projected files.
Assignment acknowledgement indicates exec, not application readiness.
Use trusted workloads only. This is not a hardened container boundary.

The manager accepts the same assignment and exit events as above. Image
import or exec failure returns imageError and records PID 0, status 126.
Fix the input and submit a higher attempt. A running journal has status
-1 and logs set to stream. A natural exit stores the actual process status.
Explicit stop, replacement and manager EOF force-stop a running application
via pidfd and record 128 plus the signal number. The anchor drains both
pipes before committing the terminal record. Restarting the manager leaves
a terminal generation stopped. Interrupted attempts use normal recovery.

## Reading application logs

From the slot directory, with the worker in its parent, use these commands.

```sh
../worker logs alpha/1
../worker follow alpha/1
../worker logs alpha/1 1
```

The first command reads the current retained output. The second replays
it and follows live output until completion or writer loss. The third
requests an archived generation by its numeric ID. The UID and attempt
must match the record. Each stream preserves its bytes on the matching
file descriptor, including NULs and partial lines. The manager's stdout
continues to carry JSON responses only.

Set segmentBytes from 4096 to 67108864 and segments from 2 to 64. Rotation
bounds the retained segment files across all generations in the slot.
Log segments and archived metadata have separate retention budgets.
A partly evicted generation returns its remaining suffix. A completely
evicted generation or a follower overtaken by rotation reports an error.
See [Streaming logs](STREAM.md) for the format and durability guarantees.

## Managed probe settings

For the S2 fixture, optionally add probes.json alongside pods.json. The manager reads it at
startup. Each entry must name a distinct configured Pod and supply all
fields. Pods omitted from the array use the defaults shown here.

```json
[
  {
    "uid": "alpha",
    "periodMs": 50,
    "timeoutMs": 2000,
    "startupDeadlineMs": 10000,
    "startupSuccesses": 3,
    "readinessSuccesses": 1,
    "readinessFailures": 1,
    "livenessFailures": 5
  }
]
```

All three checks share one serial S2 exec sample. Each helper has a
wall-clock timer of 1–60000 ms. The delay between completed samples is
10–60000 ms. Thresholds count consecutive results and range from 1 to
1000. The startup deadline must exceed the minimum time between startup
samples and can be at most 300000 ms. Allow time for exec and scheduling.

Startup gates assignment acknowledgement. Successful startup samples
also count toward readiness. After startup, readiness transitions appear
on stderr. A readiness failure alone preserves the sandbox. A startup
timeout or liveness failure ends the anchor and triggers recovery.
Thresholds are independent. Set livenessFailures above readinessFailures
to allow time to recover without a restart.

The manager watches anchor pidfds alongside stdin. On exit, it reaps the
anchor and waits up to five seconds for an empty cgroup before reusing the
same leaf, budget and state directory. A replacement archives interrupted
state and launches the saved assignment. An in-flight request may return
unavailable. The manager never replays an uncommitted request on its own.
A leaf that fails to empty or exceeds five consecutive restarts
is suspended until manager restart. Other slots continue operating.
EOF shuts down the manager without respawning anchors.

## OOM handling and backoff

The manager disables swap for each Pod when memory.swap.max is exposed.
It samples memory.events.local before launching each anchor and again
after that anchor dies. Increases in both oom and oom_kill report
OOMKilled for the Pod. A plain SIGKILL with no counter change reports
Interrupted. The cgroup covers the entire Pod with memory.oom.group
enabled, so this identifies a group failure without attributing the
allocation to a specific process.

The manager atomically replaces pod-UID/failure.json on failure. It
records reason, anchor PID, oomKills delta and backoffMs. This is the
latest failure, not an indication of current readiness. A temporary hard
link binds the first failure observation to the exact interrupted checkpoint until
recovery archives it. Stale observations cannot match a newer checkpoint.
The restart delays are 100, 200, 400, 800 and 1600 ms. The failure
count resets after 30 seconds of anchor uptime. Diagnostic write errors
produce a warning and leave sibling Pods running. The manager waits on input and pidfds during backoff.
Other Pods remain addressable. The recovering Pod returns unavailable
until respawn. Suspension is recorded with backoffMs zero.

## Managed test evidence

On Linux amd64, alpha PID 3166215 and beta PID 3166268 ran concurrently
in distinct leaves with the limits above. Alpha replacement PID 3166660
retained its leaf and rejected a late exit for attempt 1. Beta kept its
original PID and journal through alpha retirement. Restart replay rejected
a duplicate launch and beta attempt 2 ran as PID 3166770. Both leaves
were removed on shutdown. The third idle test slot had 64 MiB, 100
millicores and 12 tasks. A bounded CPU workload recorded 13 throttled
periods. A fork at 12 tasks returned EAGAIN and incremented pids.events.
Unscoped manager and slot invocations failed.

The pressure.py fixture uses a separate disposable scope. A forked
allocator joins the ceiling Pod after checking its 64 MiB memory.max,
group OOM setting and membership. The fixture checks memory.swap.max is zero. A single 72 MiB allocation triggered a kernel group OOM twice.
The test verified SIGKILL, an increased oom_kill count, OOMKilled
reports, 100 and 200 ms backoffs and two archived -3 generations. A
subsequent ordinary anchor SIGKILL produced Interrupted and -2. The
neighbor kept its original journal and handled duplicate assignments.
A third group OOM followed by EOF during the 800 ms delay exercised
recovery across a manager restart. The new manager archived generation
4 as -3 and launched generation 5. The managed two-record limit kept
only exit-4 and exit-5.

The recovery test used a 60 ms period, 1000 ms helper timeout and 4000 ms
startup deadline for alpha. It killed the live anchor with SIGKILL, sent
no assignment and observed automatic recovery after two startup successes.
Removing resolv.conf produced unready after two failures. Restoring it
produced ready after three successes with the same PID. A second removal
caused six consecutive failures, a new anchor and another generation.
Both recoveries preserved the marker inode and beta's PID and journal.

## OCI and stream test evidence

On Linux amd64, roundtrip.py imported the original S2 layout through the
general provider. With stdin at EOF it wrote A plus a newline and exited
99. Two generations, historical lookup, stale keys and terminal replay
passed. workload.py built a static application in a three-layer local
layout with plain and gzip tar data. Its 19 cases passed against the
managed worker. They covered inherited and overridden commands, environment,
working directory, links and whiteouts, natural exit 23, live stdout and
stderr before a FIFO was released, binary records, a 2 MiB burst under
a 16 KiB segment budget, explicit stop and manager shutdown. Rejection
cases exercised altered or missing blobs, incorrect diff IDs and unsafe
paths. All fixtures run in the runner's temporary workspace.

## Integration handoff

* D1 uses S2's fixed single-file OCI fixture. The packer checks the manifest,
  config, layer and ELF architecture. The anchor imports the layout under
  its manifest digest, reads the verified executable extent back and
  projects /uid and /etc/resolv.conf. The separate routed suite checks DNS.
* D2 uses the frozen S3 v0 attempt input and compares all four fields of
  every output with the golden pack in both Blood and the live runner.
  Feed one ordered assignment stream per slot to bkd.decide. Node n1 is
  a fixture. Only a start effect launches an image. A duplicate leaves the
  running attempt intact. An exit must match UID, attempt and node even
  when it carries a newer revision. The anchor owns pipes and waitpid.
  Each launch gets a new generation. The checkpoint records this number,
  the assignment and input cursor, PID, stdout and status. Pending and live
  attempts use -1, interrupted attempts use -2, OOMKilled attempts use
  -3 and the S2 exit is 37.
  A pending launch has PID 0.
* D3 re-execs the same binary for each worker. Resume requests include
  UID/attempt@generation. The anchor passes a pidfd for its unreaped child.
  The worker checks its PID and liveness and uses pidfd setns to join the
  sandbox. The logs command still takes UID/attempt for the current view.
  A namespace helper creates the fixture marker u1 only when missing on
  first attachment. It verifies the marker through /data on each probe,
  including for the synthetic replacement UID u2 with attempt 1.

## Bounded logs

Each S2 generation rotates its captured stdout into an exit record. The
default per-Pod retention budget is 32 records and 65536 serialized bytes,
whichever is reached first. The current checkpoint and journal remain
available outside that budget. See [Archive retention](RETENTION.md)
for overrides, collection ordering, tests and excluded files. OCI applications use the separate segment budget above.

## Recovery and probes

The exclusive anchor writes and fsyncs a temporary file, renames it to
checkpoint, then fsyncs the directory. It publishes journal as a separate
reader copy. Each exit-GENERATION is a separate synced file installed by
an exclusive link. Replay accepts an existing archive only if identical.
A crash between publication steps is recoverable. Startup validates the
canonical checkpoint, status, log prefix and assignment against the same
ordered input before sweeping abandoned sandbox paths. Malformed records,
legacy journals without a checkpoint and conflicting archives fail closed.

The S2 worker-death fixture keeps its anchor alive. Anchor death kills the
namespace init via PR_SET_PDEATHSIG and disconnects the monitor. Restart
archives an interrupted launch and retries its assignment under a fresh
generation. A terminal checkpoint advances past its assignment. Recovery
never signals a saved PID or uses it to re-enter a sandbox.

The worker repeatedly runs /probe and checks ABC, exit 37, projections and
the mounted marker. In the standalone S2 fixture helpers have a two-second alarm. Three consecutive
successes release the startup gate within a ten-second deadline. After
each sample the worker waits 50 ms on the anchor pipe and pidfd. It emits
health transitions on stderr and stops on disconnect, process exit or
retirement. The readiness stream is local to this fixture.

## Observed on Linux amd64

Blood 0.0.30 passed lane check and 7/7 uncached tests. The offline build
warned about Clang 23.1.3 loop vectorization. Root check and uncached
root test exited 0. The embedded manifest was
`sha256:2513ce76e19eb4721563a8e2d6704af05a4e5e2868e9417f50833dce99818fce`.
The runner checked the imported layout byte for byte against the archive.

```text
worker=3073513 adopted=3073512 ready=1
pid=3073512 samples=3
worker=3073513 reaped SIGKILL
worker=3073610 adopted=3073512 ready=1
pid=3073512 samples=3
pid=3073512 stdout=B
pid=3073512 stdout=C
pid=3073512 exit=37
```

The golden results were ok, duplicate, ok and stale, all with retry none.
All three archives contained ABC and status 37. Current logs returned ABC.
Stale log and resume requests returned stale.

The runner also executes recovery.py in a fresh slot. With the anchor
stopped via SIGSTOP, worker 3073971 reported ready=1, 0, 1 for PID 3073970
as the fixture removed and restored resolv.conf. The test killed the
anchor with SIGKILL and reaped its descendants as a child subreaper.
Recovery archived generation 1 as interrupted and completed generations
2 through 4 with the original marker inode. Further checks covered lock
contention, stale generations, a torn journal, an absent terminal archive,
idempotent restart, and refusal of malformed and inconsistent checkpoints.
The PID reuse fixture assigned the test process PID to generations 5 and
6. Both histories survived and replay completed at generation 9.

Real primitives exercised include clone with user, mount and PID namespaces,
UID/GID maps, private mount propagation, bind mount, chroot, setns, fork,
exec, pipes, pidfd_open, pidfd_send_signal with signal zero, SIGKILL,
waitpid, flock, fsync, rename, link and unlink. No host mounts were changed.

## Verified after merging the G1 baseline

On Linux amd64 with Blood 0.0.30, one combined executable with SHA-256 prefix
`920057887f67` passed the managed, ae, b, c, de and f suites, Q's native gate
and the G1 guest run with both clients. This lane's runner passed separately,
including the 19 OCI cases. The boot preflight archives without calling
bkd_init and starts its monitor without BKD_PROBES, so the retention and probe
defaults in native.c must stay usable without either.

## Limits

Each slot runs one trusted workload and one local claim. The manager
serializes event handling, so a slow startup delays subsequent commands.
Budgets and probe policies are fixed until manager restart. Wire the assignment source, node identity, claim selection, network
lease and readiness publication at integration. Recovery assumes the same
ordered fixture and a trusted private directory. The test simulated PID
reuse and exercised actual process deaths. Kernel PID wraparound, power
loss, legacy format migration and interactive exec remain unverified or
outside this lane. Managed and OCI Pods have no Service networking. The
separate integration suites cover the routed fixture. This merged version
has not run on arm64. The S2 packer and assembly support amd64
and arm64. The namespace helper writes the marker.
