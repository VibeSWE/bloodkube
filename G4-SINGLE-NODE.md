# G4 · Deployable single node

G4 passes when someone can install BloodKube on a clean Linux server, run their own container images with ordinary `kubectl apply`, reach them from another machine, and keep them running through crashes, reboots and an upgrade. It must hold on ARM64 and AMD64.

[G1](integration/g1/README.md) proved one built-in workload. [G3](G3-CONFORMANCE.md) makes the API general but runs no new containers. G4 generalizes everything below the API and replaces the test installer with a real one.

G4 starts after G3 passes. The two-host run, G2, is separate, but the network and certificate work here must not assume a single node.

Baseline: `main` at `8c2324e`. Statements about today's behavior come from reading the source and the recorded evidence, not from new runs. G3's informational run of all 462 tests may move work between packets.

## Pass when

One candidate hash per architecture satisfies all of these.

1. **Install.** The release installer sets up a clean VM of each supported distribution. The service starts at boot. There is no test PID 1, fixture credential or host container runtime.
2. **Reference app.** The scenario below passes from a second machine with unmodified kubectl and unmodified public images.
3. **Upstream tests.** The 17 tests below pass in two consecutive runs from fresh state, under G3's rules for a valid run.
4. **No regressions.** Every G3 ledger entry still passes. G1's probe workload passes as an ordinary Deployment, without the packaged profile.
5. **Upgrade.** Replacing the previous candidate's binary keeps every object, UID, volume and running container.
6. **Soak.** The reference app serves traffic for 24 hours with periodic Pod deletion and service restarts. Afterward, processes, mounts, cgroups, interfaces, firewall rules and leases match the expected inventory.
7. **Known fault closed.** The unexplained AMD64 worker failure from G1 has a cause and a regression test.

### Reference app

PostgreSQL with a persistent claim, a two-replica web front end that stores rows in it, a ConfigMap, a Secret and a NodePort Service. Pin each image by digest.

1. Deploy with `kubectl apply -f`, using default validation. Read and write rows from the second machine through the NodePort.
2. Roll the front end to a new image under steady requests, with no failed request. Then roll to an image that never becomes ready, and check that the old Pods keep serving. Roll back.
3. Kill the database process, restart the worker, restart the API, cut power to the VM and upgrade the binary, one at a time. After each, every acknowledged row is still there.
4. Exceed a memory limit and confirm only that container is killed, reports `OOMKilled` and restarts.
5. Delete everything and compare the node with its state before the app.

### Upstream tests

| # | Test | What it forces |
| --- | --- | --- |
| 1 | `[sig-node] Containers should use the image defaults if command and args are blank` | Pulled images and their configuration |
| 2 | `[sig-node] Kubelet when scheduling a busybox command in a pod should print the output to logs` | Any command, real logs |
| 3 | `[sig-node] Container Runtime blackbox test when starting a container that exits should run with the expected status` | Restart policies, counts and exit status |
| 4 | `[sig-node] InitContainer should invoke init containers on a RestartAlways pod` | Several containers in order |
| 5 | `[sig-node] Probing container should be restarted with a /healthz http liveness probe` | Real probes |
| 6 | `[sig-node] Pods should be submitted and removed` | Graceful deletion |
| 7 | `[sig-node] Pods should support remote command execution over websockets` | General exec |
| 8 | `[sig-node] Security Context When creating a container with runAsUser should run the container with uid 65534` | More than one user ID in a sandbox |
| 9 | `[sig-storage] EmptyDir volumes pod should support shared volumes between containers` | Shared Pod volumes |
| 10 | `[sig-storage] ConfigMap updates should be reflected in volume` | Live projected files |
| 11 | `[sig-storage] Secrets should be consumable from pods in volume as non-root with defaultMode and fsGroup set` | File ownership and modes |
| 12 | `[sig-auth] ServiceAccounts should mount an API token into pods` | Bound tokens and TokenReview |
| 13 | `[sig-apps] Deployment RollingUpdateDeployment should delete old pods and create new ones` | Rollout, revisions and adoption |
| 14 | `[sig-network] DNS should provide DNS for services` | Headless Services, SRV records, Pod proxy |
| 15 | `[sig-network] Services should serve multiport endpoints from pods` | General endpoints |
| 16 | `[sig-network] Services should be able to create a functioning NodePort service` | Kernel forwarding, TCP |
| 17 | `[sig-cli] Kubectl client Guestbook application should create and stop a working application` | Three Deployments, kubectl validation, Service proxy |

Names omit the `[LinuxOnly]`, `[Conformance]` and `[NodeConformance]` suffixes. No v1.37.3 conformance test covers data surviving on a persistent claim, so the reference app does.

**These invalidate a result:** a cluster that needs `--validate=false`, an image rebuilt or repackaged for BloodKube, containerd or another runtime on the host, SELinux, AppArmor or the firewall turned off to make a test pass, a field accepted and ignored without being reported, or an automatic retry. An image mirror is allowed when it serves the original digests.

## Where today's code stops

| Area | Today | Packets |
| --- | --- | --- |
| Images | One fixture image is embedded and one file is copied out of it. There is no layer unpacking or registry client | D4 |
| Sandbox | One container, `chroot`, and a single mapped user ID. No `/proc`, `/dev`, capability or seccomp setup | D5 |
| Resource limits | The separate `runtime manage` mode enforces them. The API-driven path does not | D5 |
| Lifecycle | The attempt model expects the fixture's `ABC` output and exit 37 | D6 |
| Volumes | One fixed claim and one ConfigMap key | D7 |
| Controllers | Hard-coded `ns/demo`, one replica, no rolling update | C6 |
| Networking | Two-slot address fixture, one ClusterIP, a userspace TCP relay, one Service key | E4, E5 |
| API server | One request at a time, 32 KiB bodies, 64 KiB stored entries | A5, B7 |
| Host | Run by hand from a private directory. Certificates come from an external test issuer | F5, F6 |

## Work packets

Numbering continues from G3. Each packet merges separately and keeps G1 and the G3 ledger passing.

### A5 · Durable storage under real use

**Persistence** · Requires G3

Raise the entry limit to hold a 1 MiB ConfigMap or Secret plus metadata. Remove the 256 MiB ceiling on a serialized image, or enforce a lower documented limit that refuses new writes while still allowing deletes. Add online backup and offline restore. Version the on-disk format so that later releases can upgrade it.

**Pass when** — A full disk refuses writes without corrupting acknowledged data and recovers once space returns. A restored backup has identical objects, UIDs and revisions, and old watch cursors get 410. Upgrading from the previous format survives a crash at every step.

### B7 · Concurrent API and validation

**API machinery** · Requires A5

Serve requests concurrently with keep-alive and HTTP/2. A slow log reader or watcher must not delay anyone else. Publish OpenAPI v2 and v3 from the same schema as the codecs, apply upstream defaults and field validation, and support `dryRun=All`. Accept 3 MiB request bodies, as upstream does. Reject server-side apply explicitly.

**Pass when** — Stock `kubectl apply`, `diff`, `explain` and `rollout` work with default flags. With 100 open watches and 10 log followers, writes meet the latency limit recorded at the start of this packet. The stock Go oracle finds no difference in defaulted objects.

### B8 · Pod access

**API machinery** · Requires B7, D5

Serve logs with follow, tail, previous and timestamps. Serve interactive exec, attach and port-forward over WebSocket, plus the older SPDY protocol that some clients still use. Add the Pod and Service proxy subresources.

**Pass when** — Stock kubectl completes an interactive shell with resize, copies a 100 MiB file both ways with matching hashes, and forwards a port. A dropped client leaves no process behind.

### D4 · Images

**Runtime** · Requires G3

Import OCI and Docker archives from disk, then pull from registries over TLS with authentication, mirrors and resume. Select the right architecture. Unpack gzip and zstd layers with whiteouts, links, owners and extended attributes. Store content by digest and remove unused images safely. Honor `imagePullPolicy` and `imagePullSecrets`.

Treat every archive and registry as hostile. Check each digest and size before use, bound decompression, and never follow a path or link outside the target.

**Pass when** — Unpacked trees match a reference tool for a set of public images on both architectures. A corpus of malicious archives is rejected with nothing written outside the store. A crash during a pull or cleanup leaves the store valid.

### D5 · Containers

**Runtime** · Requires D4

Run any image's entrypoint, environment, user and working directory. Give each Pod its own range of user IDs and one shared network namespace for all of its containers. Use an overlay root with `pivot_root`, and provide `/proc`, `/sys`, `/dev` and `/dev/shm`. Apply the default capability set, a default seccomp profile and the Pod's security context. Enforce CPU, memory and process limits with cgroup v2.

A Pod that asks for something unsupported, such as `hostNetwork`, `privileged` or `hostPath`, stays Pending with a reason that names the field.

**Pass when** — Tests 1, 2 and 8 pass. An escape test from inside a container cannot see host processes, files or devices, or reach another Pod's files. Exceeding a memory limit kills only the offending container.

### D6 · Pod lifecycle

**Runtime** · Requires D5

Run init and sidecar containers, restart policies with backoff, startup, liveness and readiness probes, lifecycle hooks and graceful termination. Report upstream-shaped status, conditions and events. Rotate logs. Keep today's guarantee that a worker restart adopts running containers instead of restarting them.

**Pass when** — Tests 3–6 pass. Killing the worker at each step of a Pod's life converges on restart with no duplicate container and no lost exit status. After a host reboot, Pods restart under the same UID with a higher restart count.

### D7 · Volumes and tokens

**Runtime** · Requires D5. Works with F6 on token signing

Mount `emptyDir`, ConfigMap, Secret, downward API and projected volumes with correct owners and modes, updating them atomically. Provide local persistent volumes through a default StorageClass, with `Retain` and `Delete`. Issue ServiceAccount tokens bound to their Pod, refresh them, and serve TokenRequest and TokenReview.

**Pass when** — Tests 9–12 pass. Claim data survives Pod replacement, reboot and upgrade. Secret and token files never reach persistent disk outside the API store. A deleted Pod's token is rejected.

### C6 · Controllers and scheduling

**Control loops** · Requires G3. The final check also needs D6

Reconcile any number of Deployments and ReplicaSets with rolling update, recreate, rollback, adoption and history limits. Collect garbage by owner reference. Publish EndpointSlices, and the older Endpoints, for every Service. Schedule by resource requests, node selectors, taints and volume location, and explain why a Pod does not fit.

**Pass when** — Test 13 passes. Under randomized crashes and event reordering in simulation, rollouts never drop below the allowed availability and always converge. Two applications in different namespaces with the same names never affect each other.

### E4 · Pod and Service networking

**Network** · Requires G3. The final check also needs C6 and D5

Assign addresses from a per-node prefix and persist the leases. Connect Pods to each other, to the node and out to the internet. Replace the userspace relay with kernel forwarding for ClusterIP and NodePort, covering TCP, UDP, multiple ports and session affinity. Own a separate nftables table, and never edit the host's rules.

**Pass when** — Tests 15 and 16 pass. 100 Services with 50 Pods reprogram without dropping established connections. Installing beside an active host firewall leaves its rules unchanged, and uninstalling removes everything BloodKube added. A network role restart does not interrupt traffic.

### E5 · Cluster DNS

**Network** · Requires E4

Answer for every Service and headless Pod, including A, SRV and PTR records and search paths. Return no AAAA records while the cluster is IPv4 only. Forward other names to the host's resolvers. Handle concurrent and truncated queries.

**Pass when** — Test 14 passes with both musl and glibc clients. An unreachable upstream resolver does not delay cluster names.

### F5 · Installer and service

**Host and identity** · Requires G3

Install, upgrade, roll back and uninstall with one command each. Run under systemd with a stable API address and port. Check the kernel, cgroups, ports, address ranges and disk first, and change nothing if a check fails. Stopping the service for an upgrade must leave containers running. Uninstall keeps volume data unless told otherwise.

**Pass when** — A crash at every install, upgrade and rollback step can be resumed or undone. Repeating the install changes nothing. A clean VM returns to its original file, unit, user and network inventory after uninstall.

### F6 · Certificates and access

**Host and identity** · Requires F5. Builds on [J](lanes/J/README.md)

Create the cluster CA on the node, issue and renew server, node and admin certificates, and write an admin kubeconfig that works from another machine. Allow extra DNS names and addresses. Create and rotate the ServiceAccount signing key. Use J's enrollment for the local worker so that single-node and two-host clusters share one path.

**Pass when** — With an accelerated clock, every certificate renews twice without interrupting a client or Pod. An expired, revoked or foreign credential is refused. Private keys are readable only by the BloodKube service.

### Q6 · Gate and release

**Verification** · Requires all of the above. The AMD64 investigation can start immediately

Find the AMD64 worker failure by rerunning the original suite under its lower CPU quota. Automate the reference app, soak and upgrade runs. Extend the G3 ledger with the new passes, and run all 462 tests once more as information.

Prepare the first tagged release: reproducible binaries for both architectures, checksums, signatures, a dependency list, a license, install and recovery instructions, and a plain list of what is unsupported. Move from the pinned OpenSSL 3.5.4 to a currently patched release, and recheck the Clang vectorizer warning.

**Pass when** — Both architectures satisfy every condition in *Pass when*, and someone who did not build BloodKube completes the reference app using only the published instructions.

## Order

```text
A5 storage ───── B7 concurrent API ──┐
                                     ├─ B8 pod access ─────┐
D4 images ────── D5 containers ──┬───┘                     │
                                 ├─ D6 lifecycle ──────────┤
                                 └─ D7 volumes ◄─┐         ├─ Q6 gate
F5 installer ─── F6 certificates ────────────────┴─────────┤
C6 controllers ─── final check with D6 ────────────────────┤
E4 networking ──── final check with C6, D5 ─── E5 DNS ─────┘
```

A5, D4, C6, E4 and F5 can start together once G3 passes. The longest chain begins D4 → D5 → D6, and the final checks of C6 and E4 wait on it, so staff the runtime first.

| Milestone | Packets | What you can do |
| --- | --- | --- |
| 1 · Any image | D4, D5, D6 | Run a stateless container from a public registry |
| 2 · Real applications | A5, B7, C6, D7, E4, E5 | Apply a multi-tier app that keeps its data |
| 3 · Real server | B8, F5, F6 | Install it, operate it and reach it remotely |
| 4 · Release | Q6 | Hand it to someone else |

## Risks

| Risk | Response |
| --- | --- |
| The runtime now executes untrusted images | Separate Pods by user namespace. Get an independent security review of D4 and D5 before Q6 |
| Image, registry and TLS parsers in Blood and C are new attack surface | Fuzz each one, and keep them out of the privileged process |
| A single writer cannot keep up with probes, status and leases | Measure in A5 and B7 before raising Pod counts. Set and publish a tested Pod limit |
| Distributions differ in kernel, glibc, cgroup and firewall setup | Build against an old enough glibc, and test each supported distribution in the gate |
| Changes to nodes, addresses or certificates break G2 | Keep per-node prefixes and J's enrollment path. Rerun J's suite in E4 and F6 |
| The gate is large | Merge packets independently and report milestones, but call it G4 only when every condition holds |

## Not in this gate

G4 is not conformance. It leaves out more than one node, high availability, RBAC, admission webhooks, custom resources, server-side apply, StatefulSets, DaemonSets, Jobs, autoscaling, NetworkPolicy enforcement, IPv6, LoadBalancer Services, Ingress and external storage drivers. Many Helm charts need RBAC or StatefulSets, so they will not install yet.

Until RBAC arrives, only administrators can change the cluster. ServiceAccount tokens identify a Pod but grant nothing beyond discovery, and node credentials keep their existing node-only scope. Secrets are not encrypted in the store. A NetworkPolicy object must be refused, not accepted and left unenforced.

## Decisions to make first

1. **Privileges.** Recommended: a small root service that owns mounts, cgroups and networking, with every Pod in its own user namespace. Fully unprivileged operation is safer, but limits networking and file ownership and needs extra host setup.
2. **Supported systems.** Recommended: Debian 13 and Ubuntu 26.04 LTS on both architectures. Each extra distribution adds a full gate run.
3. **Claim sizes.** Recommended: treat the requested size as a scheduling value, as many local provisioners do, and protect the node with disk-pressure limits. Hard limits need filesystem quotas that a default install may not have.
4. **License.** The public repository has none, so nobody else has clear permission to use a release. Choose one before Q6.
