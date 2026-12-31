# G0 feasibility passed on native Linux ARM64 and AMD64

These runs close the [feasibility gate](../FEASIBILITY.md) for the seven workstreams at `fa61599992c2ec2827aef49f88418c943fa0a6c2`. The original investigation reports describe the state before integration. The [ARM64 log](evidence/arm64.log) and [AMD64 log](evidence/amd64.log) record the combined tests and artifact digests. Both machines ran the workloads locally on their own CPUs.

## What passed

- **Single executable.** The staged patch replaces the S1 placeholder with S2 in the same Blood entry point. The host grants services once and re-executes itself for worker requests. Each native build contains the complete deterministic OCI archive. The probe runs as PID 1 in private user, mount and PID namespaces. Repeated start preserves the cluster ID and two different-ID requests leave it unchanged.
- **Process lifetime and limits.** Use a separate anchor to own the live probe and pipes. A disposable systemd user unit delegates the PID controller. A second process is denied with EAGAIN and the kernel increments the denial counter. The probe occupies the only slot. Without the budget the host refuses to launch. Across worker SIGKILL, reattachment and a stale attempt, one probe supplies ABC and exits 37. No probe root or live process remains in the leaf.
- **Mutual TLS.** The executable uses a statically linked OpenSSL client against an independent Python TLS peer that requires a client certificate. The peer checks the issued identity and sends an application acknowledgement after authentication. TLS 1.3 succeeded. Wrong hostname, wrong server issuer, absent client certificate and untrusted client issuer all failed. All credentials were disposable. The host has no usable PATH, HOME, OpenSSL configuration or module path in these tests.
- **Contracts.** Freeze v0 under investigations/s3. Four RustKube 1.37.3 source digests and selected fields matched commit `77df699cc8fa13cb435c035fc19dd1678015bed1`. All eight pairs, two OCI descriptors, three S4 cases, ten root tests and two combined tests passed per CPU.
- **Replay.** Blood DST `18df8e682d66eecf986fc8a2c6e5481697f0b80d` passed five focused tests at each optimization level per CPU. Dropped reply, torn tail and clean control matched the stored observations in the recorded run and two fresh replays each. All four builds produced identical trace lines. The [S4 inventory](../investigations/s4/README.md) describes the controlled model and remaining OS effects.
- **Optimized builds.** Both S4 and the combined host passed at O2 and O3 in a fresh cache with loop and SLP vectorization disabled. Blood reports a version warning for Clang 23.1.5 on ARM64 and 23.1.3 on AMD64. The wrapper records the actual compiler arguments and the runner checks the requested level and both flags. Blood 0.0.28 compiler IDs differed across hosts. See the first four lines of each log.

## Reproduce

Use an ordinary Linux account with a systemd user manager, writable delegated cgroup v2 PID controller, user namespaces, procfs, executable scratch space, Blood, Clang, cc, GNU binutils, patch, Perl, make, Python 3 and the OpenSSL command line. The provider build uses the existing Cargo source cache for openssl-src 300.5.4+3.5.4. Supply local RustKube and Blood DST repositories containing the commits above via RUSTKUBE and BLOOD_DST or their default paths under ~/Projects. Alternatively set DST_ARCHIVE to a trusted absolute path to a git archive of the exact S4 commit. The runner checks the archive commit ID and fixture bytes.

From the repository root on each target run

```bash
set -eo pipefail
g0/provider.sh | tee provider.log
case $(uname -m) in aarch64) arch=arm64 ;; x86_64) arch=amd64 ;; *) exit 1 ;; esac
g0/run.sh "$(head -1 provider.log)" 2>&1 | tee "$arch.log"
```

The provider directory printed on the first line is reusable. The runner removes the temporary package, test identities and binaries. For a cross-machine check, collect the two logs together and run the following command. Substitute the new log paths to verify a fresh pair.

```bash
python3 g0/compare.py g0/evidence/arm64.log g0/evidence/amd64.log
```

## Boundaries and owners

| Remaining work | Owner and reproducer |
| --- | --- |
| Clean install, restart after reboot and stock client interoperability | Q and F run the G1 blank-VM sequence in WORKSTREAMS.md. These native development hosts use glibc through 2.38 and a system loader. |
| Compiler qualification | F and Q repeat g0/run.sh on one pinned compiler with the vectorization warning resolved before enabling those passes. |
| Release TLS | F owns server integration, deadlines, rotation, role authorization tests, license and source review, SBOM and advisory monitoring. Rebuild both static archives and executables on provider updates and repeat all connection tests. OpenSSL 3.5.4 here is a cached feasibility input. |
| Durable adoption, arbitrary images, CPU and memory budgets | D extends the S2 lifetime test beyond its fixed build-time image, surviving anchor and PID limit. Repeat with anchor loss and a persisted volume marker. |
| Production replay and proofs | A and Q replace the simulated record and reply adapters with actual store transitions. Reuse seeds 0, 1 and 3. Scheduling, wall time and allocation remain outside the model. S4 inspected Blean at 66c6778a70dceb5f90263c1ce1624284c0e3283d. Translation and proofs remain open. |
