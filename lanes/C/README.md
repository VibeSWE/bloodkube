# C1–C4 control loops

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

[I1 integration](../../integration/c/README.md) runs these controllers with the durable API, supervisor, sandbox and node network on ARM64 and AMD64. The current standalone lane includes two additional regressions for queued removal and cross-node replacement.

## Original Dispatch evidence

Linux x86_64, Blood 0.0.28 (#8f5d68d6). Both checks returned `ok: check`.
Isolated lane and root test summaries, respectively:

```text
ok listed=0 picked=11 executed=11 passed=11 failed=0 skipped=0 refused=0
ok listed=0 picked=21 executed=21 passed=21 failed=0 skipped=0 refused=0
```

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

The fifth C4 test checks that an older snapshot without Pod cursors requires a relist.

Run just these five cases with `BLOOD_NO_VERDICT_CACHE=1 blood test -k C4`.

## Integration

Use controller(), populate cluster.nodes, deliver Deployment list/watch rows
via control_watch and call drain. Supply complete initial rows and explicit deletion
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
the ReplicaSet. Save Snapshot rows and cluster together and call control_restore then
drain after restart. Cluster includes watch cursors. Recovery filters bindings
against the complete owned Pod inventory before scheduling. Only supply
bindings managed by this controller. C4 adds cursor and Pod claim fields to
the internal snapshot. Rebuild from an authoritative list for older snapshots.
The frozen S3 v0 wire fixtures are unchanged.

## Boundaries

Real host filesystem reads and Blood JSON codecs exercise the frozen contract.
Nodes, readiness and API deliveries are fixtures. This single-writer model
assumes trusted listed state, monotone local revisions and identical equal
revisions. One explicit Service per Deployment, one local claim, unit Pod
capacity and one ReplicaSet per owner cover the lane. No selector joins,
rolling updates, durable API transactions, live watches, worker mounts or
network programming were tested. Integration must supply authoritative UIDs,
revision translation, persistence, retries and periodic resync. The code adds
no runtime process or native dependency. The original Dispatch run covered x86_64.
