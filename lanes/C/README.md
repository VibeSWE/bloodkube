# C1–C11 control loops

See the [pre-merge fixes and evidence](../../integration/c/REVIEW.md) for current qualification commands, supervisor deadlines and controller indexes. Native arm64 and both 72-hour runs remain pending.

See [C10 and C11](../../integration/c/C10-C11.md) for native qualification, upgrade evidence, controller scaling and the 72-hour acceptance procedure.

See the [C9 qualification report](../../integration/c/C9.md) for WAL recovery after failed writeback, storage identity checks, boot without login and the native acceptance commands.

See the [C8 recovery report](../../integration/c/C8.md) for the six abrupt VM cuts, service installation, enrollment and native qualification status.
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

Linux x86_64, Blood 0.0.30 (#325abf0a). The isolated checks and both
root commands exited 0. There are 18 lane cases and 38 root cases including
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

The three C6 cases use synthetic data. One fills two nodes with 128 Pods,
replaces two nonadjacent slots, corrupts the cached counts, restores and
scales to three. Another advances each replay boundary independently,
checks refusal while queued and on rollback, restores the compacted state
and reuses a name with a new UID. The third decodes a C5 snapshot.

Run just these cases with `BLOOD_NO_VERDICT_CACHE=1 blood test -k C6`.

## Integration

Use controller(), populate cluster.nodes, deliver Deployment list/watch rows
via `control_watch` and call `drain`. Supply complete initial rows and explicit deletion
events. resync queues all known keys after inventory changes. The Work row
embeds one ReplicaSet identity owned by the Deployment UID and one Pod per
slot. A monotonically increasing cluster counter supplies fixture UIDs.
Bindings map Pod UID to node name. Volume strings are cluster-wide claim
identifiers. Nodes advertise feasible claims and the first binding pins a
claim across Pod replacement. Claim pins survive cleanup. Deployment tombstones remain until collection.

Feed B's v0 Pod stream to `resource(mut c, deployment_key, event)` after
scheduling. Assignments confirm an existing binding for the live UID and node.
The controller owns the cursor for each namespaced Pod key. An accepted
deletion marks the Pod lost and queues its owner in the same call.
A claim change replaces the Pod and retains the old claim pin. This can
interrupt service while the replacement waits for feasible storage.
Deliver readiness via endpoint and drain before exposing slice.routes to E.
Finalize by withdrawing routes and removing bindings and Pods before clearing
the ReplicaSet. Save Snapshot rows and cluster together and call `control_restore` then
drain after restart. Cluster includes watch cursors. Recovery filters bindings
against the complete owned Pod inventory before scheduling. Only supply
bindings managed by this controller. C4 adds cursor and Pod claim fields to
the internal snapshot. Rebuild from an authoritative list for older snapshots.
The frozen S3 v0 wire fixtures are unchanged.

## C6 accounting and garbage collection

Scheduling, API adoption and recovery use `account_binding`. Deletion and
reconciliation use `release_binding`. Each Pod UID contributes at most once.
A zero count removes the node entry. Recovery reconstructs counts from live
bindings even if the saved counts are missing or wrong. Avoid direct writes
to the binding map. Capacity checks now use one map lookup per candidate
node. Reconciliation builds a set of occupied replica slots while filtering
Pods, then does one membership check per desired slot. These are algorithmic
changes. There is no measured latency claim.

After a complete list or a watch checkpoint, drain pending work and call
`collect_tombstones(mut c, deployments, resources)`. A and B must certify
that all events through each inclusive stream revision have been incorporated.
Use these boundaries only for streams with comparable revisions across all
keys and unique UIDs per lifetime. A maximum observed on one key is unsafe.
Without a certified boundary, retain the records. The single-slot live
adapter rebuilds from each list and has no long-lived cache to compact.

The collector rejects queued work or either boundary moving backward without
changing state. It drops finalized deleted rows through the Deployment
boundary, rebuilds the key index and drops cursors through the resource
boundary only for absent Pods. It preserves live cursors and claim pins.
Persist both boundaries with the compacted snapshot. Older or equal
deliveries are stale after collection. A new lifetime needs a new UID and
a revision above the boundary. Endpoint state is removed with its Pod.
Storage reclamation for retained volume data belongs to the volume owner.

## C7 shared integration

The current checkout supplies all providers. The shared build stages
`control.blood` and `projection.blood` directly. The adapter in
`integration/c/reconcile.blood.in` translates the store's current revision,
owner references and binding into `ListedSlot` and calls `listed_plan`.
There is no pinned source archive or controller source rewriting. Each pass
commits at most one version-checked child mutation and relists on restart.
The stock client watches EndpointSlice changes over loopback mTLS.

Run as an ordinary Linux user with the [integration prerequisites](../../integration/c/README.md).

```sh
lanes/C/live
lanes/C/live crash
```

Both commands passed on Linux x86_64 with kubectl v1.37.1. The second builds
a test-only WAL wrapper that kills the API after the binding and readiness
syncs, before each in-memory apply. Both runs also kill the supervisor
while serving a replacement Pod, reap all children in the disposable PID
namespace and start again. Recovery must use a new sandbox process, keep
the Pod UID, API inventory, WAL bytes and marker, and restore one endpoint.
The wrapper is absent from the offline candidate.

## Architecture and reboot verification

```sh
lanes/C/arm64
KERNEL=/usr/lib/modules/7.2.11-arch1-1/vmlinuz lanes/C/offline /tmp/c7-amd64
python3 -B -m unittest discover -s integration/g1 -v
# On a native Linux arm64 host with its own matching kernel
lanes/C/native-arm64 /tmp/c7-arm64
# Once both native report sets have been collected into one directory
python3 -B integration/g1/check.py --reports /tmp/c7-pair --require-cold
```

Use fresh report paths and the [G1 prerequisites](../../integration/g1/README.md).
The offline runner verifies the same executable through native Q checks and
five distinct KVM boots. The last two boots share a separate copy of the
installed disk. The first creates a bound workload and stops the services
cleanly without deleting it. The second starts from that disk with no NIC,
no installer and no new create requests. It compares all seven API objects,
ownership, the Ready endpoint, claim marker inode and contents, CLI logs and
exec output. A peer checks Pod and Service traffic and DNS on both boots.

The [amd64 guest report](../../integration/c/evidence/c7/amd64.json),
[native Q report](../../integration/c/evidence/c7/amd64.q.json) and
[run log](../../integration/c/evidence/c7/amd64.q.log) cover the same binary,
SHA-256 `d4b8fdef300af6d0d4b190d573b9be355de2e6c3e4e8a7a89ec53a97d4a6ab64`.
The guest restored Pod u6 and marker inode 38 at resource revision 11.
The arm64 cross-build ran 18 controller scenarios under QEMU user mode on
amd64 using Zig 0.14.0. C7 native arm64 verification remains pending. Earlier
G1 arm64 reports cover a different executable and cannot be paired with C7.

## Boundaries

The live profile supports one Linux node, one packaged workload, one local
claim and one Service. Reboot uses a disposable guest and test PID 1. These
checks do not establish recovery from abrupt disk power loss, production
enrollment, multi-node scheduling or arbitrary image support.
