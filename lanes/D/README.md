# D · Worker and volumes

The [D/E integration review](../../integration/de/README.md) covers the updated driver, controlled interruption and both native targets. The observations below describe the original standalone investigation.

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
  Journal snapshots contain the assignment, PID, stdout records and status
  (-1 while pending or running, PID 0 before launch). Publication uses
  fsync, rename and directory fsync. Completed snapshots are hard-linked
  as exit-PID before root removal. The logs command requires the current
  UID/attempt. Historical records stay in the private directory.
* D3 re-execs the same binary for each worker. It reloads the journal,
  matches the requested key, checks the inherited pidfd against procfs
  and tests liveness before and after namespace exec. The worker runs
  /probe again inside the live sandbox as an exec readiness check. The
  S2 fixture's expected response is ABC and exit 37. A helper inside
  the mounted root writes the fixture marker u1 on first attachment only.
  Subsequent workers verify it through /data, including the synthetic
  replacement UID u2 with its own attempt 1. A local claim directory
  survives sandbox cleanup. Startup also sweeps an injected incomplete
  projection and pending write under the exclusive anchor lock.

## Observed on Linux amd64

Blood 0.0.28 passed lane check and 2/2 uncached tests. The offline build
warned about Clang 23.1.3 loop vectorization. Root check and uncached
root test exited 0. The embedded manifest was
`sha256:2513ce76e19eb4721563a8e2d6704af05a4e5e2868e9417f50833dce99818fce`.
The runner checked the imported layout byte for byte against the archive.

```text
pid=2607438 stdout=A
worker=2607439 adopted=2607438 exec=ABC/37 marker=verified
worker=2607439 reaped SIGKILL
worker=2607442 adopted=2607438 exec=ABC/37 marker=verified
pid=2607438 stdout=B
pid=2607438 stdout=C
pid=2607438 exit=37
```

The results were ok (start u1/1), duplicate (u1/1), ok (start u1/2),
stale (still u1/2), all with retry none. PID 2607445 ran u1/2 and
2607449 ran u2/1. All three archives contained ABC and status 37.
The final current log read returned ABC. Stale log and resume requests
returned stale. The root and pending file were absent and claim/marker
still contained u1 before temporary directory removal.

Real primitives exercised include clone with user, mount and PID namespaces,
UID/GID maps, private mount propagation, bind mount, chroot, setns, fork,
exec, pipes, pidfd_open, pidfd_send_signal with signal zero, SIGKILL,
waitpid, flock, fsync, rename, link and unlink. No host mounts were changed.

## Limits

This is a serialized fixture driver for one trusted workload and one local
claim. Wire the assignment source, node identity, claim selection, network
lease and readiness publication at integration. The live anchor must survive
worker death. Full anchor or machine recovery, PID reuse in the archive,
log rotation, arbitrary images or exec commands, continuous probe scheduling,
cgroup limits, network isolation, G0 and arm64 execution remain unverified
or outside this lane fixture. The S2 packer and assembly support amd64 and
arm64. The marker writer is the namespace helper, not the S2 assembly.
