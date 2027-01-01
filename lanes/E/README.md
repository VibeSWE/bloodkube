# E1–E3 · Single-node networking

See the [combined A and E review](../../integration/ae/README.md) for subsequent native results on both CPUs and the current integration limits.

Run from the repository root as an ordinary user. No sudo, external network,
named namespaces, system resolver edits, firewall edits or host services are needed.

```sh
lanes/E/run portable
lanes/E/run
gcc -Wall -Wextra -Werror -fsyntax-only lanes/E/*.c
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
```

The portable command needs Blood only. The live command also needs Linux user,
PID and network namespaces, veth, IPv4 policy routing with port matching, Linux
headers, Blood's native compiler, Bash, util-linux unshare, timeout, file,
iproute2 and Python 3.10+. A disabled user namespace or missing kernel feature
fails the live command. It never falls back to the host. The runner creates a
temporary package, copies frozen S3 files, adds the FFI manifest and stages
`node.blood.in` as `node.blood`. This keeps the shared package free of new FFI
permissions. The three pure Blood modules also run under the root suite.

## Evidence

Local Linux arm64, Blood 0.0.28 (#cfa97bf2, store vintage #b6a0044a).
Both lane checks passed, portable and native each executed 6/6 tests.
GCC syntax and warning checks passed. Root check passed and the uncached root
suite executed 16/16 tests with no skips. Three consecutive live runs printed

```text
ok: built network.main -> node
node: ELF 64-bit LSB pie executable, ARM aarch64, version 1 (SYSV), dynamically linked, interpreter /lib/ld-linux-aarch64.so.1, for GNU/Linux 3.7.0, stripped
E1 failed bind rollback, live v0 replacement and stale delete OK
E1 Pod IP echo and E2 denied TCP/8082, route restrictions OK
E2 ClusterIP echo OK
E3 UDP/TCP DNS, readiness, deletion and replay OK
Cleanup OK: both peers removed, baseline addresses, no routes or listeners
```

The runner uses `--opt 1` because Blood warns of a Clang 23.1.5 vectorizer
miscompile at higher optimization levels. The node is one executable with C
bindings linked in. It forks for namespace setup and TCP relay without exec.
The Python driver, ip and ss are test equipment only.

## Providers and fixtures

* E1 uses the frozen `investigations/s3/inputs/lease.json` and
  `golden/lease.json` v0 pair. Blood compares every result field including
  effect and retry. The live driver replays the same requests with sandbox
  PIDs, checks codes and addresses, and verifies removal of the old peer.
  A deliberately invalid same-namespace bind leaves the pool untouched.
  The pool fences by UID, attempt and sandbox, retains deletion tombstones,
  and reserves a new slot before retiring an old one. Failed acquisition
  leaves the old lease active. Replacing with no spare slot returns exhausted.
* The live fixture runs inside `unshare -Urnpf --mount-proc`. Two child
  processes each unshare their own network namespace. The node checks namespace
  ownership and starts with loopback only. Rtnetlink creates two routed veth
  pairs, bke1 and bke2 with eth0 peers. Each sandbox gets a /32 and only
  routes to the gateway, peer and VIP. The node owns 10.0.0.254 and 10.96.0.1
  on loopback. Node-local forwarding, ARP replies for the gateway, strict
  reverse path filtering and redirect settings disappear with the namespace.
* E2 installs a synthetic local prohibit rule for TCP to 10.0.0.1 port 8082
  before creating any links. A real listener is denied and TCP echo on 8080
  succeeds. A synthetic Service maps 10.96.0.1 port 8081 to port 8080.
  Blood selects ready local owners round-robin for new connections. The C
  provider relays TCP in both directions. Empty membership closes new clients.
  The frozen `inputs/endpoint.json` and `golden/endpoint.json` v0 pair covers
  duplicate, terminating, deleted and stale events. The live driver also
  supplies a later ready event and synthetic Service revisions.
* E3 binds UDP and TCP port 53 on 10.0.0.254. Both sandboxes query
  `svc.ns.svc.cluster.local.` directly using real DNS packets. Blood returns
  authoritative IN A records with a five-second TTL, preserves the ClusterIP
  without ready members, and projects ready addresses for a headless Service.
  Tests check mixed case, AAAA NODATA, NXDOMAIN, withdrawal and stale replay.
  The echo workload and DNS clients are Python fixtures. No answers are injected.
* Explicit deletes run while the namespaces are still alive. The driver checks
  both peers and sandbox routes, waits for all three processes, compares node
  IPv4 addresses and policy rules with baseline, and checks for leftover links,
  main routes and listening sockets. PID namespace teardown also bounds failure
  paths. Temporary build files are removed on exit.

## Integration handoff and boundaries

D supplies a live namespace owner PID alongside the v0 request to
`bind_request`. Keep that process alive until release. C/B supply a Service
and individual EndpointSlice member changes to `service` and `endpoint`.
The isolated harness reads one trusted command per line after `ready` and
returns a JSON Reply. Example fixture records follow. Substitute a live
sandbox PID in the disposable namespace for 42.

```text
lease {"pid":42,"request":{"op":"add","uid":"u1","attempt":1,"sandbox":"s1"}}
service {"key":"ns/svc","revision":1,"deleted":false,"headless":false,"clusterIP":"10.96.0.1","port":8081,"targetPort":8080}
endpoint {"service":"ns/svc","uid":"u1","address":"10.0.0.1","revision":1,"state":"ready"}
```

Send a higher endpoint revision with state terminating or deleted to withdraw
a backend, and a higher Service revision with deleted true to close the proxy.
Delete the exact lease identity before closing stdin. EOF releases remaining
links and node addresses and removes the rule.

This is the two-slot IPv4 fixture topology with one reserved VIP, one Service
key and a fixed local policy. Only TCP Service forwarding is implemented.
DNS supports one uncompressed question per request and one query per TCP
connection. The synchronous DNS reader has a two-second socket timeout.
State is in memory. Durable adoption, general NetworkPolicy, multiple Services,
production stream validation, supervisor composition and full Kubernetes watch
decoding remain integration work. The disposable driver needs no other lane.
Linux amd64 execution and combined offline binary packaging remain unverified.
