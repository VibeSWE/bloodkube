# I1 · API-driven reconciliation

See [C10 and C11](C10-C11.md) for the current native and endurance gates.

See [C9](C9.md) for failed-writeback recovery, operational tests and native acceptance. [C8](C8.md) describes the original power-cut matrix.
The [C7 handoff](../../lanes/C/README.md#c7-shared-integration) covers the current
shared controller, supervisor-loss checks and the [amd64 workload reboot](evidence/c7/amd64.json).
Native arm64 qualification for this candidate is pending.

## Historical I1 evidence

C at `5a9cb2f` joins the A/B/D/E/F baseline at `d9b82d9` and includes the D/E lease and readiness fixes from `1796951`. One BloodKube executable serves the API, schedules the workload, supervises its processes and programs the node network. See the [ARM64 run](evidence/arm64.log) and [AMD64 run](evidence/amd64.log) for the binary hashes and observed identities.

## Reproduce

Use the [I2 prerequisites](../b/README.md) as an ordinary user on Linux with user, PID, mount and network namespaces enabled. From the repository root run `integration/run c` for the controller test. The full verification sequence is below.

```sh
export BLOOD_JOBS=4 BLOOD_NO_VERDICT_CACHE=1
kubectl version --client
lanes/C/run
integration/run
blood check
blood test
lanes/F/run.sh
lanes/D/run.sh
# With the pinned Go modules already in the local cache
lanes/B/run
lanes/E/run portable
lanes/E/run
```

The test provisions temporary certificates in an isolated network. It applies the combined n1 role and invokes `bloodkube start --controllers`. This explicit profile needs a fresh API store on first use. It rejects recorded assignments and persists a mode marker, so plain `start` cannot accidentally serve the same store with the controllers off. The existing API-only and recorded sandbox tests continue to use plain `start`.

The [Deployment](deployment.json) and [Service](service.json) go through stock `kubectl create --raw` over loopback mTLS. The harness checks the resulting objects through the API, stock typed reads and the built-in worker client. Python and the external clients are test drivers. The BloodKube processes run with an empty executable search path.

## Ownership and recovery

| Component | Responsibility |
| --- | --- |
| A | Commits every object change to the single-writer WAL before watch publication. The global revision supplies each new UID. |
| B | Validates the packaged manifests and exposes Deployment, ReplicaSet, Pod, Service and EndpointSlice JSON resources. A Pod has a ReplicaSet owner, a ReplicaSet has a Deployment owner and the slice identifies both its Service and target Pod. |
| C | Relists the five keys after each durable step. Rebuilds the owner index and binding from the API view, drains the queue and commits one change at a time. A restart uses the same path. |
| F | Checks the worker lease and local claim path. Passes the bound UID and revision to D over a private supervisor channel. Owns the live pidfd across worker and server restarts. |
| D | Imports the embedded image, acquires a lease, mounts the claim and waits for PID 1 to listen and persist the marker. The worker then checks the actual Pod IP or Service in a sandbox exec. |
| E | Applies C's Service and endpoint decisions, resolves the Service name and forwards TCP to the leased Pod IP. The endpoint is withdrawn before the lease is released. |

The server replies to the initiating write after its own commit. Subsequent status, binding and dependent changes get separate resource versions. A serialized reconciliation pass has a 16-step guard. A pending Pod retries placement on a 500 ms idle timer and after requests. Reasserting a live UID after a server restart keeps the same sandbox. E recognizes repeated commands by revision.

## Review findings and regression coverage

- A replacement moving between two nodes can free a pinned slot while the global binding count stays constant. C tracks slot release during reconciliation. A two-node test wakes a waiting owner in the same batch.
- Readiness can arrive between a queued removal and the next drain. C rejects observations for a removed Pod, a scaled-away slot or a superseded Deployment UID.
- The original fixture allocated UIDs from an in-memory counter. The integration derives the next identity from A and verifies the revision at commit. D and the embedded probe now accept multi-digit UIDs. The retained volume marker stays associated with the original writer.
- The original F startup path expected a pre-existing assignment. The controller path starts idle. It handles an empty sandbox slot, then waits for actual readiness before publishing the API slice. Tests assert that neither assignment file exists.

## Observed behavior

1. An unsupported image and an over-capacity Deployment return 422 without consuming a revision. A blocked claim leaves one unbound Pending Pod. Repairing the path without any API traffic schedules that same UID.
2. The worker reads its own bound Pod through mTLS. Adding the Service creates one EndpointSlice. An exec resolves `svc.ns.svc.cluster.local`, connects to `10.96.0.1:8081` and receives the live Pod UID.
3. A targeted server restart and a worker SIGKILL preserve WAL bytes, sandbox PID, network namespace, marker inode and object identities.
4. Removing and recreating the Service closes and restores the listener without replacing the Pod. Deleting the Pod gives its replacement a fresh UID and the same marker. A stale UID delete returns 409.
5. Deployment deletion withdraws the slice and removes the Pod and ReplicaSet. Recreating the owner with the Service already present works. Scaling to zero retains the ReplicaSet and removes the workload.

## Remaining limits

The profile supports one combined Linux node, namespace `ns`, Deployment `demo` with zero or one replica, a fixed local claim, the embedded probe image, the `app=demo` selector and Service `svc` on the packaged ports. Only the fields in the examples are modeled. This profile serves JSON. The separate I2 suite retains Kubernetes Protobuf coverage. The controller uses serialized in-process storage access and synchronous supervisor calls. Slow or failed actuator work can delay requests or end the supervisor. Dynamic multi-node discovery, general OCI workloads, rolling updates, arbitrary claims, enrollment and recovery after host reboot remain open. These native namespace runs do not qualify G1.
