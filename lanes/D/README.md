# D · Worker and volumes

From the repository root, run as an unprivileged Linux user with Blood,
a C compiler, Python 3, procfs and user namespaces enabled.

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

## Integration handoff

* D1 uses S2's fixed single-file OCI fixture. The packer checks the manifest,
  config, layer and ELF architecture. The anchor imports the layout under
  its manifest digest, reads the verified executable extent back and
  projects /uid and a fixture /resolv.conf. DNS is untested.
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

Blood 0.0.28 passed lane check and 2/2 uncached tests. The offline build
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

This is a serialized fixture driver for one trusted workload and one local
claim. Wire the assignment source, node identity, claim selection, network
lease and readiness publication at integration. Recovery assumes the same
ordered fixture and a trusted private directory. The test simulated PID
reuse and exercised actual process deaths. Kernel PID wraparound, power
loss, legacy format migration, log rotation, arbitrary images or exec
commands, cgroup limits, network isolation, G0 and arm64 execution remain
unverified or outside this lane. The S2 packer and assembly support amd64
and arm64. The namespace helper writes the marker.
