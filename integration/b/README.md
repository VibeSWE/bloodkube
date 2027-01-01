# I2 durable API

B at `a0ef35b` joins the A/D/E/F binary at `a2ee9f8`. The [ARM64 run](evidence/arm64.log) uses kubectl v1.37.4. The [AMD64 run](evidence/amd64.log) uses kubectl v1.37.1 and includes the offline Kubernetes v0.37.3 Go codec oracle.

## Reproduce

Use the [I3 prerequisites](../f/README.md) plus stock kubectl in PATH. Run from the checkout root as an ordinary Linux user. The test creates disposable credentials, an isolated network with loopback, a temporary home and an empty kubeconfig. The server and worker run with an empty executable search path.

```sh
export BLOOD_JOBS=4 BLOOD_NO_VERDICT_CACHE=1
kubectl version --client
integration/run b
```

Use `integration/run` for all five suites with one binary. The recorded runs also ran `lanes/F/run.sh`, `blood check` and `blood test`. The separate [B oracle](../../lanes/B/README.md) needs a populated Go module cache.

## Review and design

- **Identity.** F validates cluster, role and peer certificate before B handles a request. Only the verified common name supplies the principal. The test issuer grants `admin` full access. A node can read and update status on its assigned live Pod. A deleted row no longer authorizes the previous node. Discovery requires a valid cluster client certificate.
- **Commit.** A owns the exclusive lock on `api/store.wal`. The server recovers before advertising its port. Each request runs against one view of the current rows and retained events. B checks UID and resourceVersion, then A checks the key revision and syncs one proposal. Only a successful commit reaches subscribers or the caller. A storage fault stops the server, except for capacity rejection before writing.
- **Revision.** B previously derived revisions from the fixture history length. The adapter uses A's watermark and floor, walks eight-event pages and includes live rows older than the watch window. A delete retains its payload for replay. After 64 newer changes, old cursors return 410 and clients can relist.
- **Transport.** The listener accepts HTTP/1.1 over loopback mTLS. It bounds headers at 8 KiB including the identity prefix, and JSON bodies at 32 KiB. It accepts Content-Length or plain chunked input for kubectl. Ambiguous framing and unsupported query parameters are rejected. The server serializes replay and subscription with writes. Up to eight open watches receive newline JSON or length-prefixed Kubernetes Protobuf events.

## What the tests observe

1. Stock kubectl creates a Pod using `create --raw`. The API binds it to n1. Discovery, a typed stock GET and the bundled worker client read the stored assignment.
2. A different node's status write and a worker delete return 403. A stale status update returns 409. The harness compares both the collection revision and the complete WAL before and after rejection.
3. Live JSON and Protobuf watches receive the committed update at revision 3. The server is killed while the worker stays up. The replacement reads the saved status. After deletion and a targeted restart, stock kubectl resumes at 3 and observes the deletion at 4. A second subscriber replays from 2 and follows recreation at 5.
4. Deployment writes advance the watermark to 71. The harness checks expiration, a stock Pod list with a surviving older row, a typed Deployment GET and the next Pod deletion at 72.

## Limits

This gate covers the [B object projection](../../lanes/B/README.md) with a synthetic workload. The [I1 suite](../c/README.md) now connects to a live D/E sandbox through the controller profile. Installation and certificate enrollment remain separate. The serialized server rebuilds a view per request. Slow readers can delay other requests until the socket timeout. Lists must fit one page, watch clients reconnect to the replacement port, and A retains its single-member 16 MiB WAL limit. These runs exercise process crashes and planned restarts. They do not qualify power-loss recovery or general Kubernetes compatibility.
