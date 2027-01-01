# C1–C5 control loops

Run from the repository root on a local Blood installation.

```sh
lanes/C/run
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
```

The runner stages only the root package manifest, frozen DTOs, S3 inputs and
goldens, and lane Blood files in a fresh temporary directory. It checks the
package, disables the test verdict cache and removes the staging directory.
Root discovery also includes the lane. No Python producer or running service
is required.

## Evidence

Linux x86_64, Blood 0.0.30 (#744b3256). The isolated checks and both
root commands exited 0. There are 12 lane cases and 22 root cases including
the lane. Both test commands disable the verdict cache.

- C1 synthetic watch fixtures exercise indexed FIFO coalescing, two owners,
  stale and duplicate revisions and full resync.
- C2 synthetic node inventories exercise readiness, capacity, missing local
  data, stable bindings, scale-down and a late release waking pending work.
- C3 frozen investigations/s3 inputs/resource.json and golden/resource.json
  compare all four result fields for six deliveries. A synthetic single-replica
  Deployment without a claim and a node readiness change drive u1 to u2.
  The stale delete leaves one binding on n2.
- C3 frozen inputs/endpoint.json and golden/endpoint.json under the same S3
  directory compare all four fields for five deliveries. After every event,
  rebuild the queue and index, drain, resync and drain again. Each pass checks
  one Pod creation, one bind and one active binding. Exactly one route write
  occurs through duplicate readiness, then one withdrawal through termination,
  deletion and stale replay. The final watermark is 3.
- C3 synthetic fixtures check cascading cleanup with an unrelated owner,
  name reuse with a new UID, and JSON snapshot recovery with a pending
  deletion. The replacement waits for the pinned volume node to return.

- C4 synthetic restart replay checkpoints a deletion before queue drain,
  injects an orphan binding and restores twice. Historical assignments and a
  newer delivery for the retired UID cannot recreate a binding. The current
  assignment replays as duplicate. One Pod and one binding remain.
- C4 synthetic storage fixtures change the claim while retaining the owner.
  They check route withdrawal, old claim retention, replacement placement,
  pending recovery without a feasible node and reuse of released capacity
  by a waiting Pod within the same drain.

- C5 synthetic relists replay the durable ReplicaSet, pending Pod and bound
  Pod in sequence. Two subsequent plans retain the same UID and issue zero
  binds. A mismatched owner causes replacement.

Run just the four C4 cases with `BLOOD_NO_VERDICT_CACHE=1 blood test -k C4`.

## Integration

Use controller(), populate cluster.nodes, deliver Deployment list/watch rows
via watch and call drain. Supply complete initial rows and explicit deletion
events. resync queues all known keys after inventory changes. The Work row
embeds one ReplicaSet identity owned by the Deployment UID and one Pod per
slot. A monotonically increasing cluster counter supplies fixture UIDs.
Bindings map Pod UID to node name. Volume strings are cluster-wide claim
identifiers. Nodes advertise feasible claims and the first binding pins a
claim across Pod replacement. Claims and Deployment tombstones survive cleanup.

Feed B's v0 Pod stream to `resource(mut c, deployment_key, event)` after
scheduling. Assignments confirm an existing binding for the live UID and node.
The controller owns the cursor for each namespaced Pod key. An accepted
deletion marks the Pod lost and queues its owner in the same call.
A claim change replaces the Pod and retains the old claim pin. This can
interrupt service while the replacement waits for feasible storage.
Deliver readiness via endpoint and drain before exposing slice.routes to E.
Finalize by withdrawing routes and removing bindings and Pods before clearing
the ReplicaSet. Save Snapshot rows and cluster together and call restore then
drain after restart. Cluster includes watch cursors. Recovery filters bindings
against the complete owned Pod inventory before scheduling. Only supply
bindings managed by this controller. C4 adds cursor and Pod claim fields to
the internal snapshot. Rebuild from an authoritative list for older snapshots.
The frozen S3 v0 wire fixtures are unchanged.

## C5 live integration

The additional provider tests use a local Git object. They require the pinned
commit below, Linux user, PID, mount and network namespaces, procfs, Python 3,
a C toolchain with static libc, OpenSSL development files, iproute2, kubectl
and Blood. Run unprivileged. The scripts stage and remove private copies.

```sh
git cat-file -e 35ec5e3ed402a029ea92a5932fbdfc0645938214^{commit}
lanes/C/live
lanes/C/live crash
```

Both commands exited 0 on Linux x86_64 with kubectl v1.37.1. The normal
run took 66.68 seconds and the crash run took 112.89 seconds including builds.

The runner takes the combined providers from that commit, substitutes this
checkout's controller and projection, and uses adapter.blood.in for the API
list conversion. Three helper names are prefixed in staging to avoid collisions.
The combined executable reads authoritative objects from the API store at one
revision and commits one version-checked child mutation per pass. It relists
after writes and restart. The pending retry checks local storage availability.
The client watches EndpointSlice changes over loopback mTLS in a disposable
network namespace. The controller has no separate long-lived watch connection.

The ordinary run checks a blocked claim, binding after repair, a real sandbox,
worker readiness, DNS/TCP and endpoint publication, API restart, worker death,
Service withdrawal, Pod replacement with the original marker, stale deletion,
cascading cleanup and scale to zero. The crash variant instruments only the
staged WAL provider. It arms two one-shot SIGKILLs after the pending Pod is
observed. Each fires after a successful write and fsync, before in-memory apply.
The client requires different API PIDs after binding and readiness, consumption
of both markers, unchanged Pod UID and exactly two Pod revision increments.
It then runs the remaining lifecycle assertions.

## Architecture verification

```sh
lanes/C/arm64
# Run on physical or virtual Linux arm64 hardware for native acceptance
lanes/C/native-arm64
```

On x86_64, arm64 converts the 12 lane test bodies into one Blood entry point,
cross-compiles and links statically with Zig 0.14.0 (override ZIG with its
absolute path), checks the ELF architecture and executes with qemu-aarch64-static.
That run exited 0 with QEMU 11.1.2. On aarch64 the same command runs the
ordinary lane tests. The native-arm64 gate also requires both live runs and
root verification. This host is x86_64, so native arm64 remains outstanding.

## Boundaries

The standalone tests use synthetic nodes and frozen v0 inputs. The live
profile supports one node, one packaged workload, one fixed claim and one
Service. Multi-node scheduling, rolling updates, host reboot, loss of the
supervisor and native arm64 execution are outside the evidence here. The
cross-build covers controller logic and fixture decoding only.
