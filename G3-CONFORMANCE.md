# G3 · Conformance gate

G3 passes when the unmodified Kubernetes v1.37.3 conformance binary completes its setup against BloodKube and eight named tests pass on ARM64 and AMD64. These tests exercise the API only. None of them runs a container.

G1 proved one packaged workload. G3 replaces the hard-coded API underneath it with a general one, and gives every later change an upstream pass count to move.

G2 is the integrated two-host run that [Lane J](lanes/J/README.md) lists as outstanding. G3 does not depend on it. The two can proceed in parallel, apart from the shared Node object described in F4.

Baseline: `main` at `0a42298`. The suite has never been run against BloodKube. Statements below about what fails today come from reading the BloodKube and upstream v1.37.3 sources. Q4 checks them first.

## Pass when

1. Upstream `e2e.test` v1.37.3, checked against a pinned SHA-256, completes suite setup against the installed binary.
2. All eight tests below pass in two consecutive runs from fresh state on each architecture, with one candidate hash per architecture.
3. The full G1 run still passes with that same candidate.
4. The Q4 negative controls fail for the expected reason.

| # | Test | What it forces |
| --- | --- | --- |
| 1 | `[sig-api-machinery] server version should find the server version` | `/version`, plus all of suite and namespace setup |
| 2 | `[sig-api-machinery] Discovery should validate PreferredVersion for each APIGroup` | Consistent discovery, including paths with a trailing slash |
| 3 | `[sig-network] Services should find a service from listing all namespaces` | The `default/kubernetes` Service and all-namespace lists |
| 4 | `[sig-node] ConfigMap should update ConfigMap successfully` | Any name, any data, update |
| 5 | `[sig-node] ConfigMap should run through a ConfigMap lifecycle` | Strategic merge patch, label selectors, deletecollection |
| 6 | `[sig-node] Secrets should patch a secret` | A new kind with byte fields |
| 7 | `[sig-node] Lease lease API should be available` | A new API group, microsecond times, not-found errors |
| 8 | `[sig-api-machinery] Watchers should observe add, update, and delete watch notifications on configmaps` | Concurrent filtered watches with `in` selectors |

Test names omit the `[Conformance]` and `[NodeConformance]` suffixes. Tests 1–4 are the first milestone. Tests 5–8 complete the gate.

**These invalidate a result:**

- `--allowed-not-ready-nodes=-1`, `--minStartupPods=-1` or `--e2e-verify-service-account=false`. Each skips part of setup.
- `--kube-api-content-type=application/json`. The suite defaults to protobuf.
- Automatic retries, a patched test binary, a proxy that rewrites requests, or responses special-cased for a test.
- A Node reported Ready without a live worker behind it.

`ConfigMap should fail to create ConfigMap with empty key` is deliberately excluded from the gate. It passes on any error, so it would pass today's API if setup allowed it. Record it, but do not count it until the server returns the correct 422.

## What the suite needs before the first test

| Step in upstream setup | Request | BloodKube today | Owner |
| --- | --- | --- | --- |
| Wait for schedulable nodes | List Nodes with `fieldSelector=spec.unschedulable=false` | No Node resource. Unknown query parameters return 400 | F4, B6 |
| Check system Pods | List ReplicationControllers, ReplicaSets and Pods in `kube-system` | No ReplicationController resource | B5 |
| Check system DaemonSets | List DaemonSets in `kube-system` | Missing. Upstream only logs a warning, but serve an empty list | B5 |
| Read server version | `GET /version` | 404. Setup logs it, test 1 fails on it | B5 |
| Find the IP family | Get Service `default/kubernetes` | Only `ns/svc` is accepted | C5 |
| Create a test namespace | POST a Namespace with a random name and labels | No Namespace resource | B5 |
| Wait for its ServiceAccount | List and watch `default` by `metadata.name` | No ServiceAccount resource | C5, B6 |
| Wait for its CA bundle | List and watch ConfigMap `kube-root-ca.crt` by name | Only `ns/settings` is accepted | C5, B6 |
| Tear down | Delete the Namespace | Missing | C5 |

All of this traffic is protobuf by default. The controller profile returns 406 to a client that accepts only protobuf and rejects protobuf request bodies.

The v1.37.3 client first tries a watch with `sendInitialEvents=true` and falls back to list plus watch on an error. G3 may keep rejecting that parameter. It must not accept and ignore it, because the client would then wait for a bookmark that never arrives.

## The central change

`machinery.Object` has 14 fixed fields. Everything else in a request is discarded or refused. A user-created Pod returns 201 without its containers, and no controller ever runs it. No amount of routing work fixes that, so the stored object has to change first.

- **Store the whole object.** Keep the validated document plus an extracted key, UID, resourceVersion and labels. Use group, resource, namespace and name as the key, with an empty namespace for cluster-scoped kinds.
- **Drive both codecs from the schema.** The pinned v1.37.3 IR at RustKube `77df699` already describes the fields, protobuf tags and defaults. Extend the generator from its S3 projection to every kind served. Do not hand-write encoders per kind. RustKube `main` now carries only the v1.38.0 IR, so stay on the pinned commit.
- **Never lose a field silently.** Store known fields even when BloodKube cannot act on them. Handle unknown fields according to the request's `fieldValidation`. A Pod the runtime cannot run stays Pending with a reason.
- **Turn the packaged workload into a controller restriction.** C and D keep reading their narrow projection from the stored documents. The API stops enforcing the names `ns`, `demo`, `svc`, `settings` and `data`.

## Work packets

These continue the numbering in [WORKSTREAMS.md](WORKSTREAMS.md). Each one is a separate mergeable increment that keeps G1 passing.

### Q4 · Upstream runner

**Verification** · Can start immediately

Run the pinned `e2e.test` for each architecture from outside the guest, over G1's isolated test link. Adapt RustKube's `tools/nightly-conformance` slice runner and JUnit analysis. Its scripts pin v1.38.0, so replace the archive hashes and test lists. Give the suite a disposable kubeconfig with F's test credentials. Save the JUnit file, full log, exact flags, candidate hash and test binary hash.

**Pass when** — The current binary produces an archived failing report that names the first failed setup step. A stopped server, a skipped test and a forbidden flag are each rejected as a pass.

### A4 · Document storage

**Persistence** · Can start immediately

Store opaque documents under the new keys. Convert existing stores on open, or refuse them with a clear error. Raise the 64-event watch window, which every resource in the cluster shares. Keep the 64 KiB entry limit for G3 and return a typed error above it.

**Pass when** — The A crash matrix and epoch tests pass with documents of varied size. A G1 store either upgrades with identical UIDs and revisions or is refused untouched.

### B4 · Schema-driven codecs

**API machinery** · Can start immediately

Generate JSON and protobuf decoding and encoding for the G3 kinds, including request bodies, `DeleteOptions`, lists, watch events and `Status`.

**Pass when** — Fully populated objects of every served kind survive JSON to store to protobuf and back. The stock Go codec oracle finds no difference. A malformed or truncated body returns 400 and leaves the revision unchanged.

### B5 · General resource registry

**API machinery** · Requires A4, B4

Replace the hard-coded routes with a table of resources, scopes and verbs. Generate discovery from the same table so that it cannot advertise something the server refuses. Serve arbitrary names, cluster-scoped objects, all-namespace lists, update and `/version`. Set `creationTimestamp` and generate UIDs in the standard format.

**Pass when** — A table test calls every advertised verb and gets something other than 404 or 405. Creating an object in a missing namespace returns 404. The I2 authorization and conflict tests still pass.

| Kinds for G3 | Status |
| --- | --- |
| Namespace, Node, ServiceAccount, Secret, Lease | New, full CRUD |
| ConfigMap, Service | Generalize to any valid object |
| Pod, Deployment, ReplicaSet, PersistentVolumeClaim, EndpointSlice | Store in full. Only the packaged shapes run |
| ReplicationController, DaemonSet | List and watch only, always empty. Reject writes |

### B6 · Selectors, patch and filtered watches

**API machinery** · Requires B5

Add equality and set-based label selectors, and field selectors for `metadata.name`, `metadata.namespace` and `spec.unschedulable`. Add JSON merge and strategic merge patch, deletecollection, and bookmarks when requested. Match watches by resource, namespace and selector instead of exact path. An object that stops matching a selector must produce a DELETED event. Return 400 for an unsupported selector.

**Pass when** — Tests 5–8 pass individually. A replay test compares filtered watch output with a fresh list after every event. A slow watcher cannot block another client's request.

### C5 · Namespaces and system objects

**Control loops** · Requires B5

Create the system namespaces, `default/kubernetes`, and a `default` ServiceAccount and `kube-root-ca.crt` in every namespace. Delete a namespace through Terminating, remove its contents, then remove the object.

**Pass when** — A crash at each step of creation and deletion converges on restart. Deleting a namespace leaves no objects behind and does not touch any other namespace.

### F4 · Real Node object

**Host and identity** · Requires B5. Coordinate with J

Publish the Node from the worker's own identity, with capacity, addresses and a Ready condition renewed through a Lease. Use the same object shape for J's enrolled workers so that the two-host run does not need a second one.

**Pass when** — Killing the worker without restart makes the Node NotReady within a stated deadline. Recovery makes it Ready with the same UID. One node cannot write another's status.

### Q5 · Gate report and ledger

**Verification** · Requires all of the above

Run the eight tests, then all 462 once as information only. Write a pass-only ledger in RustKube's format, and fail any later change that loses a recorded pass.

**Pass when** — Both architectures satisfy every condition in *Pass when*, and `integration/g1/check.py` accepts fresh G1 reports for the same candidates.

## Order

```text
Q4 baseline ──────────────────────────────┐
A4 storage ──┐                            │
             ├─ B5 registry ─┬─ B6 ───────┤
B4 codecs ───┘               ├─ C5 ───────┼─ Q5 gate
                             └─ F4 ───────┘
```

Start Q4, A4 and B4 together. Agree the stored document layout between A4 and B4 before either writes code. Tests 1–4 become reachable once B5, C5, F4 and B6's field selectors are in, so do those selectors before patch.

## Risks

| Risk | Response |
| --- | --- |
| The API serves one request at a time, opens a new TLS connection for each, and rebuilds its view from the log | Run the eight tests serially. Measure request latency in Q4. Fix the view rebuild if setup or a test times out |
| Only eight watches can be open | Return a retryable 429 at the limit. Record the peak in Q5 |
| Generalizing the API breaks the packaged workload | Run the I1 suite on every packet and the full G1 run at B5 and Q5 |
| An AMD64 worker failure during G1 development was never explained | Archive logs from any recurrence. A rerun does not clear it |
| Two-host work changes Node, identity or storage at the same time | Merge F4's Node shape first and have J consume it |

## Not in this gate

G3 does not make BloodKube conformant. It leaves out arbitrary images, more than one running workload, general Services, RBAC, admission, OpenAPI, server-side apply, custom resources and rolling updates. `kubectl apply` still will not work, and `kubectl create` still needs `--validate=false`, until OpenAPI arrives.

The informational 462-test run picks the next gate. The likely candidate is ordinary container images and general Pods, because the Node and Storage areas hold 195 of the 462 tests and mostly need running containers.

Stay on v1.37.3 until G3 passes. Upstream stable is v1.38.0 with 467 tests, and moving the schema and the suite together would make failures harder to place.

## Decisions to make first

1. **Existing stores.** Recommended: refuse old stores with a clear error. All known ones are test data, and migration adds crash cases to prove.
2. **Unrunnable Pods.** Recommended: store them and leave them Pending with a reason, as Kubernetes does. Rejecting them is simpler, but blocks later API-only Pod tests.
