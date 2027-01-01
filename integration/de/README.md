# Runtime and network integration

D at `f1b800f` joins A and E at `f760bb9`. The [ARM64 run](evidence/arm64.log) and [AMD64 run](evidence/amd64.log) each built one executable with store, runtime and network roles. Each log includes the native compiler version, OCI manifest digest and executable SHA-256. The same executable ran the D/E lifecycle and the A/E regression in separate disposable namespaces.

## Review decisions

- **Launch ordering.** The anchor creates a private network namespace owned by the disposable node's user namespace. The child inherits it before entering its own user, PID and mount namespaces. The anchor restores its own network namespace, acquires a lease through E and only then releases the child to execute the embedded image. Standalone D also gets a private network namespace.
- **Service readiness.** The embedded PID 1 binds port 8080, creates or reads the mounted marker and emits A. D publishes readiness. A new exec process enters the sandbox and resolves `svc.ns.svc.cluster.local.` using the projected `/etc/resolv.conf`. It connects to the returned ClusterIP on port 8081 and checks the UID returned by PID 1. D withdraws readiness and releases the lease before allowing the workload to exit.
- **Worker lifetime.** The anchor retains the PID descriptor and pipes. Only the explicit `--interrupt-worker` fixture option kills the first worker. The second worker adopts the same live PID. Repeating the lease request returns duplicate and the same IP. The normal control exercises a single recorded assignment without fault injection.
- **Replacement.** The original driver injected a replacement after the event loop, bypassing assignment checks. Replacements now enter through the same stream. A newer Pod UID can start at attempt one. A stale assignment cannot displace the newer Pod and a repeated exit cannot retire a process twice. Exit archives use a suffix if the PID was already archived.
- **Cleanup.** The test checks the attempt results, four successful service calls across three sandboxes, worker identities, explicit lease releases, marker retention, logs, exits and final namespace inventory. A pending file and abandoned projection exercise the startup sweep.

## Reproduce

Use an ordinary Linux account with the [A/E prerequisites](../ae/README.md), a static libc development archive, nested user namespaces, bind mounts, pidfds and procfs. From the repository root run

```sh
export BLOOD_NO_VERDICT_CACHE=1 BLOOD_JOBS=4
integration/run
lanes/D/run.sh
blood check
blood test
```

For the focused test use `integration/de/run`. For the storage fault matrix and the standalone network suite use `integration/ae/check`. The build uses the S2 packer's optional prebuilt ELF input for the C workload. Its default assembly path and the frozen S3 contracts remain available. Python stages fixtures and checks observations. The Blood runtime exchanges typed lease, Service and endpoint records with the network role over private pipes. The executable re-execs itself for that role and the workers.

## Gate status

This covers the D/E portion of [I3](../../WORKSTREAMS.md) with a surviving anchor, a recorded assignment stream, one local claim, one disposable node and a fixed Service. The [I3 run](../f/README.md) adds F supervision. B and C will supply live resource changes. Anchor loss, a general image importer and cgroup enforcement in this combined path remain open. The [G1 runs](../g1/README.md) separately cover installation and reboot. Run only in the private temporary directories created by the harness. The runtime owns and sweeps known paths in its working directory.

The linker warns about static glibc name service dependencies in the embedded test workload. Both target builds resolved the name inside a minimal chroot with no shared libraries installed there. Other libc versions and resolver configurations require separate qualification. The outer Blood host still needs the system loader and glibc.
