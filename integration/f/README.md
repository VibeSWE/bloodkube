# I3 supervised sandbox

The integration combines F at `ccc64d0` with the A/D/E baseline at `7162dc4`. A single executable supplies the host commands, local mTLS endpoint, worker, runtime anchor, store and network roles. The [ARM64](evidence/arm64.log) and [AMD64](evidence/amd64.log) logs contain native build hashes, loader dependencies and the lifecycle observations.

## Reproduce

Use the [D/E prerequisites](../de/README.md) with OpenSSL command-line tools for the disposable test issuer. Start in the repository root as an ordinary Linux user.

```sh
export BLOOD_JOBS=4 BLOOD_NO_VERDICT_CACHE=1 BK_SOAK=1
integration/run
lanes/D/run.sh
lanes/F/run.sh
blood check
blood test
```

Use `integration/f/run` for the host and supervised sandbox tests only. The full runner also exercises the D/E and A/E paths with the same executable. BK_SOAK adds a 32-second hold before the combined-role restart to catch the old probe and anchor deadlines.

The runner uses the native G0 OpenSSL archives when found under ~/.cache/bloodkube-g0.*. OPENSSL_DIR can select a directory containing the original include tree, libssl.a and libcrypto.a. Explicit paths must match the recorded G0 archive digests. Without a cached provider the build falls back to the system development files for the F fixture's supported versions. The recorded runs used static OpenSSL 3.5.4 and checked the resulting ELF dependencies. The outer executable requires glibc. The linker warning for the embedded workload's static resolver is covered by live DNS checks on these targets only.

## Review and handoff

- **Startup.** F checks the installed identity and credentials before starting children. A recorded workload in a private workload directory opts a worker or combined node into the D/E path. Server-only ignores the workload. Without a recorded workload the worker remains idle. The current fixture uses the exact assignment `ns/p u1 n1` and one local S3 assignment in `workload/input.json`.
- **Readiness.** D starts E, mounts the claim, obtains the lease and gates the embedded PID 1. D retains the pipes and journal. It sends a pidfd over a private Unix socket to F. F passes the live handle only to the worker. The worker keeps its exclusive service lock across exec and verifies its credentials, journal and live sandbox identity. A new exec in the sandbox checks the marker, resolves the Service and connects via the ClusterIP before the worker reports ready.
- **Restart.** Both operator-requested restart and SIGKILL recovery reuse the same anchor. The tests compare the PID, network namespace, node interface index and marker inode. Invalid credentials prevent a requested restart from stopping the healthy worker. The combined test also reads the Pod over mTLS before and after worker and server restarts.
- **Shutdown.** F stops the worker and closes the anchor control socket. D finishes the log, withdraws the endpoint, releases the lease, archives exit 37 and shuts down E. The test checks the final journal, the single exit archive and the namespace inventory. Startup, exec checks and shutdown remain bounded. A healthy supervised sandbox can stay idle until shutdown.

## Scope

The I3 acceptance rule allows a recorded assignment. This runner uses a fixed Service, one Pod and a local claim inside disposable namespaces. The issuer is external test equipment. Enrollment, rotation, general API and controller delivery, anchor-loss recovery, stock kubectl interoperability and clean-VM installation remain outside this test. The pinned TLS archives establish feasibility only. Release qualification requires reviewed provider inputs and another native run on both targets.
