# J · Standalone worker enrollment

This lane runs the red profile with combined n1 and worker-only n2. It does
not change G1 or qualify G2. The integrated two-host run remains outstanding.

## Reproduce

From the repository root on Linux with Blood 0.0.28, a C compiler and F's
native G0 OpenSSL build in the cache or OPENSSL_DIR, run

```sh
blood check
blood test
lanes/J/run.sh --portable
lanes/J/run.sh
```

The portable path stages, checks, tests and builds without opening sockets.
The live path adds Python 3, the openssl CLI for disposable fixtures and
independent verification, unshare, iproute2 and unprivileged user and network
namespaces. Setup errors fail the run. There is no fallback to host networking.
To retain a binary, use

```sh
out=$(mktemp -d)
lanes/J/stage.sh "$out"
(cd "$out" && blood build enroll.main --offline --opt 1 -o "$out/bk")
```

Observed on Linux ARM64 with Blood 0.0.28 and the hash-checked G0 archives.
Root check succeeded and all 34 root tests passed. Both staged runs passed
five tests including two inherited F tests. The live run passed expiry,
operator revocation, pinned enrollment, restart, lost issuance and renewal,
node scope, log reconnect and leave. The native binding also passed
`cc -Ivendor/include -Wall -Wextra -Werror -fsyntax-only binding.c` in staging.
No AMD64 or separate-host result is claimed here.

## Operator flow

Run each command from the indicated private state directory. Use a local
filesystem supporting flock, fsync and atomic rename. The disposable setup
in live.py creates n1's ca.pem, P-256 ca.key, server.pem and server.key
with F's red.bk.test name and server:n1 identity. Provision **only ca.pem**
to n2 over a trusted path. Obtain the SHA-256 DER fingerprint independently
from the operator. Keep the issuer directory and its signing key private.

```sh
# n1 prints the public invitation and CA pin. Start the listener explicitly.
bk invite worker
bk serve --test-link 6444

# n2 prints pending and the public request ID.
bk join --test-link 6444 "$invitation" "$pin" red n2 worker

# On n1 compare the ID directly with n2 and review all three keys.
bk pending
bk approve "$request_id" 300

# Repeat the original command on n2, including after a disconnect.
bk join --test-link 6444 "$invitation" "$pin" red n2 worker
bk get --test-link 6444 n2
bk logs --test-link 6444 n2
bk renew --test-link 6444 n2

# On n1 export JSON lines. Revoke locally or run leave on n2.
bk peers
bk revoke "$request_id"
# Alternative on n2
bk leave --test-link 6444 n2
```

Use --loopback on both ends for local development. The only other listener
binds 192.0.2.1 and requires source 192.0.2.2. The worker binds that source
explicitly. There is no implicit listener. The port is TCP for enrollment.
UDP 51820 is reserved for N. Exit 64 indicates invalid command arguments,
65 a denied operation or identity mismatch, 70 a provider, transport or
publication failure, and 75 a lock failure. Pending is a successful submission.

## Recovery and authorization

* The Blood state machine holds a directory lock per transaction. The Linux
  binding writes mode 0600, syncs, renames and syncs the directory. It saves
  worker.key and serving.key (Ed25519) and wg.key (X25519) before connecting.
  The request ID hashes the exact space-separated join line including the
  invitation, CA pin, cluster, name, role and three ordered public keys.
  The two Ed25519 keys independently sign TLS exporter material bound to
  that line. The operator approves the WG public key as part of the digest.
  WG possession on the tunnel is N's responsibility.
* A public invitation cannot authorize operations. One pending slot is
  immutable. Review the ID out of band to detect a different first claimant.
  Approval stores the digest and absolute expiry before any signing.
  Repeating approval cannot extend its lifetime (1–3600 seconds). Join
  retries within that window return the saved pair. Expired or revoked
  bootstrap cannot reopen the slot. A new enrollment after expiry without
  issuance or after leave needs fresh disposable state in this prototype.
* F's TLS 1.3 context checks the server credentials. The worker trusts only
  the pinned CA, checks the exact server name, organization, CN and EKU,
  and verifies each leaf against its local key. The serving leaf has
  serving:n2 and DNS n2.red.bk.test. It cannot authenticate as a client or
  pass the control-plane name check. The server allows a certificate-free
  bootstrap handshake. All assignment, log, renewal and leave operations
  require the verified system:node:n2 client certificate and current issuance.
  F's allowed predicate checks the stored assignment.
* Issued contains a generation and both base64 DER leaves plus the preceding
  client leaf for lost renewal responses. The worker replaces its credentials
  file (generation and both leaves) in one rename. Renewal refreshes one-hour
  certificates on the same keys before expiry. Only the immediate predecessor
  can replay renewal, with no assignment access. Approval expiry limits
  bootstrap, independent of issued leaf validity. A durable revocation
  tombstone blocks both paths. Revocation is enforced by J per request.
* The peers command emits one public JSON object per line. n1 is generation 1.
  n2 appears on issuance, advances on renewal and advances again on revocation.
  Duplicate reads are stable. The tombstone retains the approved key.
  No private key is transmitted or exported.

## Evidence boundaries and integration

The harness runs real issuer and worker processes in separate directories in
one disposable network namespace with both documentation addresses on lo.
It kills and restarts the issuer, drops encrypted replies through a loopback
TCP proxy and compares durable bytes across retries. It checks individual
key substitutions, copied requests without signatures, wrong pins and roles,
strict leaf purposes, stale client denial, scoped reads, renewal replacement
and revocation. No external host, firewall or service is involved.

The assignment (`ns/p uid2 n2`), log lines and n1 voter file are fixtures.
Log lines travel as separate TLS writes with a terminal marker. The CLI
buffers the bounded response and reconnects on a new invocation. This is
a finite stream without a follow cursor. J never writes Raft membership.
The unchanged voter fixture checks isolation only. The stale peer consumer
in live.py is a reference check. N still needs to consume the records,
reject stale generations and configure the tunnel and prefixes.

Integration must connect the actual one-voter store, B assignments and D log
source, load the atomic bundle in F's worker and serving endpoints, propagate
revocation to other listeners, and schedule renewal. Compile F's tls.c only
once as in stage.sh (binding.c includes it). The serial listener, one pending
slot, local operator access, trusted clock and disposable issuer are test
profile limits. No production CA management or two-host G2 assertion is made.
