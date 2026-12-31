# Seven parallel workstreams for the first boot

The lanes below can all build against the G0 fixtures. Each heading names the scope for one owner. The numbered changes in each row are intended as separate mergeable increments. Integration can begin as soon as the named producers are ready.

| Lane | First change | Second change | Third change |
| --- | --- | --- | --- |
| A · Persistence | A1 append, sync, recover and inject torn tails | A2 one-voter commit, compare-and-set and monotonic revisions | A3 snapshot lists, replay, compaction and overload limits |
| B · API machinery | B1 generate metadata, core and apps subset plus discovery | B2 implement object lifecycle, status, binding and authorization hook | B3 negotiate JSON and protobuf, list/watch and return typed errors |
| C · Control loops | C1 build indexed queues, resync and idempotent ownership | C2 reconcile replicas, volume placement and scheduler binding | C3 publish EndpointSlices, remove dependents and converge after replay |
| D · Worker | D1 import the embedded OCI image and prepare projected files | D2 supervise sandboxes, attempts, probes, logs and exec | D3 adopt after restart, bind local volumes and collect abandoned resources |
| E · Network | E1 allocate addresses and create and release interfaces | E2 program local forwarding and policy before sandbox traffic | E3 serve cluster DNS over UDP and TCP and update from endpoint changes |
| F · Host and identity | F1 plan roles and journal installation and recovery | F2 wire the supervisor, TLS identities, access checks and service modes | F3 integrate kubectl subset, status, doctor and safe restart |
| Q · Verification | Q1 run the same workload contract in simulation and clean VMs | Q2 add reference traces, fault coverage and proof checks | Q3 record gate reports on both architectures and check for hidden dependencies |

## Lane handoffs

### A · Store

**Persistence** · Requires G0

Build one-voter Raft, WAL recovery, MVCC transactions, list snapshots, watch history and compaction behind the store contract.

**Pass when** — Every acknowledged mutation survives the crash matrix. A watch either continues without gaps or explicitly requires relist.

### B · API & wire

**API machinery** · Requires G0

Generate the first schema subset, then implement discovery, REST, status, binding, conditional writes, list/watch, JSON and Kubernetes protobuf with a fixture store.

**Pass when** — Stock-client traces reproduce the expected objects, conflicts, watch resume and expired-history response.

### C · Controllers

**Control loops** · Requires G0

Implement list/watch queues, Deployment to ReplicaSet to Pod, scheduling and binding, EndpointSlice projection, selection of a feasible local volume node and cleanup.

**Pass when** — A replayed workload converges twice without duplicate Pods, bindings or endpoints.

### D · Runtime

**Worker and volumes** · Requires G0

Build the native image store, sandbox lifecycle, persistent attempt journal, logs, exec, probes, projected files and local volume handling.

**Pass when** — Adopt a live process after worker restart, preserve the volume marker and reject a stale exit from a previous attempt.

### E · Network

**Connectivity** · Requires G0

Configure local IP allocation, interfaces, routes, policy, ClusterIP and node DNS from synthetic Service and EndpointSlice updates.

**Pass when** — Two isolated sandboxes pass Pod IP, Service IP and DNS checks in order. Delete both and show no leaked owned resources.

### F · Startup & PKI

**Host and identity** · Requires G0

Implement the role planner, install journal, supervisor, pinned TLS provider, scoped certificates, local CLI and authorization decisions.

**Pass when** — Repeated startup preserves identity. The server-only role starts no worker. A worker identity cannot act as a server.

### Q · Test harness

**Native acceptance passed on Linux ARM64 and AMD64.** The [verification report](integration/q/README.md) separates candidate replay, simulation and proof results. See G1 below for clean-guest qualification. Blean correspondence remains pending.

**Verification** · Requires G0

Wire production transitions to deterministic providers. Prepare the independent stock client, clean-host runner, fault corpus and selected Blean obligations.

**Pass when** — The runner catches a deliberately missing endpoint, includes the seed and trace, and fails a sweep if its required fault never fires.

## Three integration tests that run independently

### I1 · Reconcile

**Passed on native Linux ARM64 and AMD64** with A’s durable store and a live D/E sandbox. See the [controller review and evidence](integration/c/README.md).

**Control loops** · Requires B, C

Replace recorded API responses with the real API over a fixture store. Reconcile a Deployment and Service against a synthetic worker.

**Pass when** — The worker observes one bound Pod. Injected readiness creates one endpoint and deletion removes it.

### I2 · Durable API

**Passed on native Linux ARM64 and AMD64** with a synthetic workload. See the [durable API review and evidence](integration/b/README.md).

**API machinery** · Requires A, B, F

Connect the authenticated API to real storage and the supervisor. Exercise both local clients and stock kubectl over TLS.

**Pass when** — Watch across a restart, check stale-write conflict and verify a denied mutation leaves the revision unchanged.

### I3 · Live sandbox

**Passed on native Linux ARM64 and AMD64** with a recorded assignment. See the [supervised sandbox review and evidence](integration/f/README.md).

**Worker and volumes** · Requires F, D, E

Connect the actual supervisor, worker, runtime, storage mounts and node networking to a recorded assignment.

**Pass when** — A real sandbox resolves a Service, writes a marker and survives a worker restart without creating a second container.

I1 may keep a fixture store, I2 may keep a synthetic workload, and I3 may use a recorded assignment. A shared upstream interface need not delay these tests once frozen. These allowances end at G1.

## G1 — remove every shortcut

### G1 · Offline single node

**Integration** · Requires I1, I2, I3, Q

**Passed on native ARM64 and AMD64 KVM.** The [qualification report](integration/g1/README.md) covers the packaged workload through stock kubectl and the embedded client. Both paths verified private sandbox startup, second-sandbox traffic, independent API and worker restarts, Pod replacement, volume continuity and cleanup. Guest syscall traces recorded no unexpected IP destinations during installation or either lifecycle. The scope is one combined node with disposable credentials and a test installer.

Run the full path on blank amd64 and arm64 VMs with external DNS and registry access blocked. Use a stock client over an isolated test link.

**Pass when** — Install twice, reboot, deploy, resolve, exec, read logs, replace the Pod, recover its volume marker and clean up. Keep evidence from both architectures.

The integration owner consumes one candidate hash per architecture. An external CRI, fake Node status, injected DNS response, preloaded host image or out-of-band controller invalidates the result. Allow a separate test host on an isolated link for stock kubectl. Explicitly enable that listener after checking local-only startup. A second run with the embedded CLI checks the standalone experience.

1. Begin from a clean VM with an empty image store. Block registry, internet and external DNS access. Capture the process tree, network attempts and installation changes.
2. Run the install plan, apply twice and reboot. Check cluster and node IDs. Ensure a private sandbox passes its local checks before scheduling the packaged workload.
3. Create a ConfigMap, claim, Deployment and Service. Watch the bound Pod reach Ready. Verify logs and exec, then query Pod IP, Service IP and DNS from another sandbox.
4. Write a volume marker. Restart the API and worker independently. Verify the live container identity is unchanged. Delete its Pod and confirm a different UID now serves the same marker.
5. Delete the workload and compare the resource inventory with the baseline. Account for intentionally retained volume data. Archive the timeline and the first failed assertion if any.

| First failing observation | First owner to investigate |
| --- | --- |
| New ID after repeat install or no listener | F, then A for recovered metadata |
| No binding or wrong placement | C against the B watch trace |
| Pod bound but sandbox absent | D against the actual UID and attempt |
| Pod IP fails, Service IP fails or only names fail | E checks routes, then endpoint projection, then DNS. C checks missing EndpointSlices |
| Record disappears after acknowledged write | A with Q replaying the commit boundary |

A reproduced fault is a fixture for the next run. The primary measure of progress is the number of checks running with real providers and passing on both targets.

## After G1

| Gate | Goal | Requires | Plan |
| --- | --- | --- | --- |
| G2 | Integrated two-host run | [J](lanes/J/README.md), the N tunnel and G3's Node object | Not written |
| G3 | First upstream conformance tests | G1 | [G3-CONFORMANCE.md](G3-CONFORMANCE.md) |
| G4 | Deployable single node for any container image | G3 | [G4-SINGLE-NODE.md](G4-SINGLE-NODE.md) |

## Dispatch baseline

The S1–S3 investigations are retained unmodified. S4 is a report and a copy of the trace data from VibeSWE/blood-dst commit 18df8e682d66eecf986fc8a2c6e5481697f0b80d. Its commands refer to that repository. G0 integration and testing use a separate directory. For each packet, put implementation in an independent package under lanes/<letter>/ or uniquely prefixed root Blood files. Leave the shared S3 inputs immutable. Make your own deterministic checks runnable from the root. Record exact results and unmet acceptance conditions. The first integration gates require real providers before acceptance.
