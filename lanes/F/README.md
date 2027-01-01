# F · Linux host and identity

[Integrated F/D/E](../../integration/f/README.md) covers the current supervisor, both architectures and the live runtime hook. [Integrated B/A/F](../../integration/b/README.md) serves persisted Pods over mTLS. [Integrated C](../../integration/c/README.md) adds the optional `start --controllers` profile for the combined n1 role. The standalone F test exercises the idle worker without a workload.

Run from the repository root as an ordinary user. The runner stages this standalone package outside the checkout, builds offline, exercises one executable and deletes the temporary directories. It prefers matching native G0 archives and otherwise uses system OpenSSL development files. Python 3, the OpenSSL CLI, readelf and a native Blood toolchain are test dependencies. No registration, live install, network dependency or other lane is required.

```sh
lanes/F/run.sh
cc -Wall -Wextra -Werror -I/usr/include/openssl-3 -fsyntax-only lanes/F/*.c
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
```

For the optional S1-style embedded build, point OPENSSL_DIR at a local directory containing include/openssl, libssl.a and libcrypto.a. The runner checks both recorded native archive hashes before staging the archives under unique names. The exact command on this machine was

```sh
OPENSSL_DIR="$HOME/.cache/bloodkube-g0.m2sNm040" lanes/F/run.sh
```

## Original lane observations

Linux 7.3.0-11-1-ARCH aarch64, uid 1000. Blood 0.0.28 #cfa97bf2, store #b6a0044a differs from S1's compiler #43475fb3. Both builds warned of a known Clang 23.1.5 loop-vectorization miscompile at -O2/-O3. Recheck with a fixed compiler before release. The C warning check and both Blood checks passed. Each lane run executed 2/2 Blood tests uncached. Root executed 10/10 uncached. Both binaries produced the same harness results.

```text
F1 build v0 3/3, read-only plan, recovery and corruption passed
F2 auth v0 3/3, server isolation, mTLS rejection and substitution passed
F3 local GET, status, doctor, preflight, targeted restart and crash recovery passed
Worker-only role and crash budget passed
```

readelf NEEDED for system OpenSSL 3.5.10 included libssl.so.3, libcrypto.so.3, libc.so.6 and ld-linux-aarch64.so.1. With static OpenSSL 3.5.4 only libc.so.6 and ld-linux-aarch64.so.1 remained. The bridge selects those exact fixture versions and requires a matching runtime. These are test inputs. Select and review one patched provider for both release targets, record provenance, flags, archive hashes and notices, monitor advisories, rebuild both binaries and rerun rejection and loader checks after updates.

## Entry point and handoff

Use a trusted private working directory owned by the caller with mode 0700. The executable uses the S1 conventions of caller-supplied identifiers, Stable writes, /proc/self/exe, explicit trust and loopback only.

* `plan CLUSTER NODE ROLE TARGET` and `apply CLUSTER NODE ROLE TARGET` accept roles combined, server and worker and targets linux/amd64 and linux/arm64. The target is plan metadata. F publishes `services(role)` for D/E/Q. Apply takes a directory lock, writes an immutable intent and publishes an identical committed identity with a second durable write. Matching retries finish pending state. A complete pair allows read-only repeats even during supervision. A mismatch, absent intent with existing identity, or divergent pair fails closed. Status and startup require both records. The frozen build fixture supplies cluster, role, target and compiler. The harness supplies node n1, compares all v0 output fields and checks inode, mtime and bytes.
* `start` supervises the planned children and prints `ready ROLE PID PORT` per child. Direct `service server` and `service worker` validate the installed role and credentials and hold separate exclusive journal inode locks. Server uses an ephemeral IPv4 loopback port. Worker reports zero and waits for D's runtime hook. Send s or w on supervisor stdin to preflight and restart one service, q or EOF to drain. Three unexpected exits are retried per group lifetime. The fourth stops the group. A stopped child gets a bounded TERM grace period before KILL and reap. A failed credential preflight preserves the old process. Failure after stopping a child shuts the group down. Restart can change the port.
* `status` reports the identity and service lock occupancy. `doctor` also checks local chains, names, key pairs and certificate scope. Test-only external issuer creates one-day EC identities outside the binary. The temporary directory holds ca.pem and the required server or worker .pem and .key pair. TLS 1.3 uses cluster organization, serverAuth with server:NODE and CLUSTER.bk.test SAN, or clientAuth with system:node:NODE. No issuer key is installed. Tests reject wrong trust, name, missing client cert, server as client, foreign cluster, worker as server and wrong service role.
* `kubectl get pod NS/NAME PORT` uses the worker credential. Standalone F uses an `assignment` fixture (exact bytes `ns/p u1 n1`). The integrated server authorizes the verified peer against the current Pod in A. The frozen auth stream drives real TLS reads, including reassignment to n2. Denied v0 results retain the fixture UID in the harness only. HTTP 403 discloses no Pod. The local client handles bounded, connection-close JSON responses only.

Exit codes include 64 for usage, 65 for identity conflict, 70 for provider or supervisor failure, 75 for busy or unsafe directory and 77 for role, credential or access denial.

## Original handoff gaps

The journal cut is a reconstructed post-intent fixture. Power loss, reboot, hostile directory changes and real service-manager installation remain untested. The harness uses temporary provisioned identities and recorded assignments. Enrollment, rotation, revocation, production key custody, general API handling, stock kubectl, workload adoption and live health checks remain integration work. The server processes one request at a time with socket timeouts. No native amd64 build or static archive pin was verified here. Run the same tests and dependency inspection on both clean targets before qualification. G0 composition and I2/I3 remain separate.
