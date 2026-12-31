# Lane B · Kubernetes 1.37.3 API fixture

Run from the repository root with Blood, Python 3.10+, sha256sum and Go 1.26+
with the k8s.io/api, apimachinery and client-go v0.37.3 dependency graph
already in the module cache.

```sh
lanes/B/run
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
```

The runner checks all seven SHA-256 pins before generation. It stages the
Blood sources (remove the final .in) and generated schema in a disposable
package named machinery so the root package never imports lane code.
The Go oracle runs offline with GOPROXY=off, GOSUMDB=off and a local
toolchain. Its transport only reads fixture files. No listener is opened.
Python and Go are generation and test tools only. The implementation uses
Blood std and has no runtime subprocess or architecture-specific dependency.

## Evidence in this checkout

- All seven pins matched. Lane blood check passed and the uncached lane
  run executed 7 tests, 7 passed, 0 skipped, 0 refused.
- Root blood check passed. Uncached root blood test executed 10 tests,
  10 passed, 0 skipped, 0 refused.
- Both .json and .pb traces passed the stock v0.37.3 universal decoder,
  watch decoding and client-go RESTClient replay. The Go oracle marshals
  a core/v1 Pod as JSON input. Blood exports create at revision 1, list
  after binding to n1 at 2, Running at 3, stale status Conflict (409),
  delete at 4, and a resume from 2 with MODIFIED then DELETED. After
  compaction the same cursor returns Expired (410). Client-go recognizes
  IsResourceExpired and relists zero items at 4. Deployment decoding
  preserves 130 replicas across a status update to 3 ready replicas.
- The separate authorization test denies node n2 at revision 2, asserts
  the history length remains 2, then accepts n1 with that same version.
  A replay leaves revision 3 unchanged. Deleting by the old UID after
  recreation returns 409 and leaves revision 5 unchanged.

## Scope and handoff

S3 v0 schema.json pins apigen/ir/v1.37.3 at RustKube
77df699cc8fa13cb435c035fc19dd1678015bed1 including the four original
IR digests. Generation uses the frozen projection only. It emits tag
constants, typed JSON records and legacy discovery. S3 auth rows drive
policy tests and store goldens drive conflict and expiry cases. Resource
fixtures are pinned as lifecycle references. REST uses server-assigned
UIDs and conditional writes, so a repeated stale PUT conflicts even where
the internal S3 operation log records a duplicate.

Call serve(mut db, principal, request) with fixture() as the initial Store.
The caller supplies the authenticated principal, method, path without
query, JSON body, Accept string, watch flag and resourceVersion cursor.
Response carries HTTP code, media type and bytes. Discovery GETs are public.
The fixture allowed hook grants admin all operations and an assigned
system:node:<name> Pod reads and status PUT only. Replace this hook with
F's trusted policy integration. Replace history, latest, scan and compact
with A's atomic compare-and-write, snapshot and cursor translation.
The fixture revision is the number of appended events. No rejected
operation appends. Compaction advances a logical floor without pruning.

| Route or representation | Supported subset |
| --- | --- |
| GET /api, /apis, /apis/apps, /api/v1, /apis/apps/v1 | Legacy JSON discovery |
| /api/v1/namespaces/{ns}/pods and /apis/apps/v1/namespaces/{ns}/deployments | Collection POST and GET, named GET, PUT with matching metadata.resourceVersion, DELETE with optional UID/version preconditions |
| Named /status and Pod /binding | GET and conditional PUT on status, POST Binding with target.kind Node and target.name on an unassigned Pod |
| Object fields | name, namespace, uid, resourceVersion, labels.app, Pod spec.nodeName and status.phase, Deployment spec.replicas and status.readyReplicas |
| Accept | First supported bare application/json, application/vnd.kubernetes.protobuf or */* in a comma list. Empty defaults to JSON. Unsupported object media returns 406 |
| Wire output | JSON or k8s magic plus runtime.Unknown for objects, lists and Status. Watch uses newline JSON or big-endian length-prefixed raw WatchEvent with embedded Unknown. Extra apps counters, list and envelope tags are checked against stock codecs |
| List and watch | Latest namespace snapshot. Empty or zero watch cursor emits current ADDED objects. Positive cursor resumes strictly after that revision. Below floor returns 410, malformed or future returns 400 |

The store, principals, transport, request sequence and object contents
are fixtures. The Kubernetes codecs and REST client are real. Tests cover
finite buffered streams and client response handling. They do not exercise
a live apiserver, TLS, durable storage, concurrent writes or network framing.
Writes accept JSON only. Unknown fields are discarded. No general schema
validation, admission, defaulting, patch, selectors, pagination, long-lived
watch, quality weights, aggregated discovery or full kubectl compatibility
is claimed. The Pod and Deployment projections omit container and template
data and cannot launch workloads. Linux amd64/arm64 single-binary builds
and durable I2 integration remain unverified.
