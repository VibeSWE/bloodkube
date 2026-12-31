# D · Worker and volumes

The [D/E integration review](../../integration/de/README.md) covers the updated driver, controlled interruption and both native targets. The observations below describe the original standalone investigation.

From the repository root, run as an unprivileged Linux user with Blood,
a C compiler, Python 3, procfs and user namespaces enabled. The multi-Pod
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

## Managed Pods

The combined executable exposes this mode as `bloodkube runtime manage`.
Run `integration/run managed` for the [ARM64 follow-up](../../integration/q/reconciliation/README.md).
The managed mode uses local probes. Routed workloads continue through F and E.
The commands below use the standalone lane executable.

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
Send a higher attempt to start again. A matching assignment after an
interrupted checkpoint retries with a new generation.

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

## Managed test evidence

On Linux amd64, alpha PID 3166215 and beta PID 3166268 ran concurrently
in distinct leaves with the limits above. Alpha replacement PID 3166660
retained its leaf and rejected a late exit for attempt 1. Beta kept its
original PID and journal through alpha retirement. Restart replay rejected
a duplicate launch and beta attempt 2 ran as PID 3166770. Both leaves
were removed on shutdown. The third idle test slot had 64 MiB, 100
millicores and 12 tasks. A bounded CPU workload recorded 13 throttled
periods. A fork at 12 tasks returned EAGAIN and incremented pids.events.
Memory enforcement was verified by membership and memory.max readback.
The test did not induce OOM. Unscoped manager and slot invocations failed.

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
  attempts use -1, interrupted attempts use -2 and the S2 exit is 37.
  A pending launch has PID 0.
* D3 re-execs the same binary for each worker. Resume requests include
  UID/attempt@generation. The anchor passes a pidfd for its unreaped child.
  The worker checks its PID and liveness and uses pidfd setns to join the
  sandbox. The logs command still takes UID/attempt for the current view.
  A namespace helper creates the fixture marker u1 only when missing on
  first attachment. It verifies the marker through /data on each probe,
  including for the synthetic replacement UID u2 with attempt 1.

## Recovery and probes

The exclusive anchor writes and fsyncs a temporary file, renames it to
checkpoint, then fsyncs the directory. It publishes journal as a separate
reader copy. Each exit-GENERATION is a separate synced file installed by
an exclusive link. Replay accepts an existing archive only if identical.
A crash between publication steps is recoverable. Startup validates the
canonical checkpoint, status, log prefix and assignment against the same
ordered input before sweeping abandoned sandbox paths. Malformed records,
legacy journals without a checkpoint and conflicting archives fail closed.

Worker loss leaves the live anchor in charge. Anchor death kills the
namespace init via PR_SET_PDEATHSIG and disconnects the monitor. Restart
archives an interrupted launch and retries its assignment under a fresh
generation. A terminal checkpoint advances past its assignment. Recovery
never signals a saved PID or uses it to re-enter a sandbox.

The worker repeatedly runs /probe and checks ABC, exit 37, projections and
the mounted marker. Helpers have a two-second alarm. Three consecutive
successes release the startup gate within a ten-second deadline. After
each sample the worker waits 50 ms on the anchor pipe and pidfd. It emits
health transitions on stderr and stops on disconnect, process exit or
retirement. The readiness stream is local to this fixture.

## Observed on Linux amd64

Blood 0.0.28 passed lane check and 3/3 uncached tests. The offline build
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

## Limits

Each slot runs the trusted S2 workload and one local claim. The manager
serializes event handling, so a slow startup delays subsequent commands.
It does not dynamically resize budgets or automatically respawn a failed
anchor. Wire the assignment source, node identity, claim selection, network
lease and readiness publication at integration. Recovery assumes the same
ordered fixture and a trusted private directory. The test simulated PID
reuse and exercised actual process deaths. Kernel PID wraparound, power
loss, legacy format migration, log rotation, arbitrary images or exec
commands and network isolation remain outside this lane. The S2 packer and assembly support amd64
and arm64. The namespace helper writes the marker.
