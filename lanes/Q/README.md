# Q verification · v0

[Native A–F verification](../../integration/q/README.md) runs the production binary, records both target reports and checks the pair. The instructions below cover the standalone model and optional guest inputs.

Run from the checkout root on native Linux amd64 or arm64 with Blood 0.0.28,
a native compiler, Python 3.10+ and GNU readelf. Everything under this lane
is test infrastructure. The runner builds a single Blood model executable in
a temporary package. No helper, test image, Python or Lean dependency is
added to the product.

```sh
lanes/Q/test.sh
lanes/Q/run.sh --report /tmp/q.json
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test
```

The full lane test includes loopback-only HTTP fixtures if kubectl is on
PATH. The standard run uses no server. Omit --report for JSON on stdout.
The following two commands **must exit nonzero**. The test script verifies
the diagnostics as well as the exit statuses.

```sh
lanes/Q/run.sh --omit-endpoint --report /tmp/q-missing.json
lanes/Q/run.sh --suppress-faults --report /tmp/q-unfired.json
```

## Original Dispatch evidence

[Saved report](local-arm64.json) from Linux aarch64, kernel
7.3.0-11-1-ARCH, Blood 0.0.28 #cfa97bf2, store #b6a0044a. Native dev build,
3/3 Blood tests, 7/7 host tests, both expected failure runs, root check
and 13/13 uncached root tests passed. The report records the executable
hash, interpreter and libc.so.6, the only direct shared library observed.
The two v0 OCI entries are synthetic empty-layer digest fixtures.

| Target | Native model and file replay | Clean VM | G1 |
| --- | --- | --- | --- |
| linux/arm64 | passed | pending | pending |
| linux/amd64 | pending | pending | pending |

Neither system QEMU executable was present. Transport unit tests mocked
QEMU for both targets. No guest, upstream server, live cluster, candidate
or TLS listener was used. A report records only its own run. Archive
separate files from each native host and candidate. Missing optional tools
are shown as null or pending. An explicitly requested provider must succeed.

## Q1 · Shared workload

The gate verifies all 18 S3 hashes and exact equality of the two S4
recordings. It consumes the v0 endpoint and trace input/golden pairs.
The Blood projection tracks one service and lifetime across five events.
It preserves the deletion watermark. The missing-route control caught seed
0 at zero-based action 0, expected 10.0.0.1, observed an empty value.
The same comparator rejects extra, missing and unequal rows and reports
the observed prefix, action, seed and first divergence.

workload.py defines the ordered 23-action plan and one checker for both
providers. The simulated host timeline is scripted. Only the endpoint
transition and fault model execute in Blood. For integration, feed real
observations into check using the schema in the saved report. Bind generated
cluster/node IDs on first install and Pod/container IDs at Ready. Require
continuity after reboot and independent restarts, a new UID and the same
marker after replacement, and a clean final inventory. Boolean values are
provider assertions for the named actions. Collect the raw measurements
independently before accepting G1.

## Q2 · Replay and proofs

Each run replays all three recorded draws, with two additional fresh Blood
processes per draw and two independent temporary-file runs using real write,
fsync, close, reopen and, for the fragment, truncate. Compare ordered events,
token, pre-retry mask, retry, total and final bytes against the frozen data.

| Seed | Cut / power | Mask | Observed outcome |
| --- | --- | --- | --- |
| 0 | 1 / 700 | 3 | stable B, lost reply, dedup |
| 1 | 2 / 519 | 1 | surviving fragment, trim, append |
| 3 | 0 / 561 | 3 | clean, no retry |

All ended with exactly `A\nB\n` and total 2. Fault credit requires observed
delivery or fragment events and the matching recovered state and retry.
Each draw also runs without injection. Suppressing all cuts failed with
`unfired required faults: lost-reply, torn-tail`. Draws are supplied directly,
with no DST dependency. Power is token metadata because every issued byte
is synced. Interruption and reply withholding are logical cuts. No kernel
crash, network loss, RNG, clock, concurrent scheduling or production WAL
was tested.

The stock client was kubectl v1.37.4 linux/arm64. The 1.37.3 comparison
target remains a fixture. reference.py exercises the S4 conditional
ConfigMap vector in configmap.json against an ephemeral loopback fixture.
Observed POST 201, PUT 200, stale PUT 409, GET 200 and lastOp B, value 2.
The retry reuses the original opaque version. The EndpointSlice fixture
returned only the ready address 10.0.0.1. No request used the user's context.

Blood exhaustively checked all eight valid mask/ID pairs. Lean 4.37.1
(6be762c4573d467cf3159beda61a8e74cc269a36) checked repeatCommit, keepOther
and included in Commit.lean on the independent two-bit specification.
The runner discovers that local Elan toolchain or a direct Lean binary.
Blean export was unavailable. Translation, trap freedom and correspondence
to compiled Blood remain pending. Select verification.commit in a compatible
blood-blean exporter and discharge the same obligations on its u64 domain
restricted to masks 0..3 and IDs 1 and 2.

## Q3 · Opt-in integration

```sh
lanes/Q/run.sh --guest arm64 --kernel "$KERNEL" --initrd "$INITRD" \
  --candidate "$CANDIDATE" --report /tmp/q-arm64.json
lanes/Q/run.sh --guest amd64 --kernel "$AMD_KERNEL" --initrd "$AMD_INITRD" \
  --candidate "$AMD_CANDIDATE" --report /tmp/q-amd64.json
lanes/Q/run.sh --stock-port 16443 --ca "$TEST_CA" --expect-ip "$POD_IP" \
  --report /tmp/q-stock.json
```

The guest command requires a supplied Linux kernel and matching test
initramfs with a guest observer. QEMU boots with no NIC, a new sparse
4 GiB virtio disk, private copies of the inputs and a 900 s timeout.
No host disk, install command, credentials or network bridge is supplied.
The observer is an integration input, still pending with the candidate.
Read fw_cfg opt/q/plan (JSON request with plan, arch and sha256) and
opt/q/candidate (binary). Verify the digest, persist progress on the scratch
disk across reboot, run the plan, emit one serial line starting with
`Q_REPORT ` followed by JSON and power off. Echo the request under
`request`, emit normalized v0 projection results under `endpoint` and
ordered action/value objects under `timeline`. See the saved report's
workload and fixture fields. Never copy fixture responses into guest runs.

The ELF check requires the target architecture, standard GNU loader or
static linkage, only the listed system libraries in providers.py and no
RPATH/RUNPATH. The observer must report preloads, extra helpers, downloads,
external attempts, injected DNS, synthetic Node status and leftover resources.
This relies on truthful instrumentation. ELF inspection alone cannot detect
dynamic loading or execution. F/D/E integration still needs process, network,
installation-delta and volume-retention evidence.

The separate stock command performs one read-only TLS EndpointSlice GET
through an explicitly supplied isolated loopback listener for ns/svc, with
a public test CA and empty kubeconfig. It requires an independently prepared
test link allowing that read. It never opens a listener on the guest. The
offline VM has no such link. The [G1 integration runner](../../integration/g1/README.md) separately
exercises both clients on both targets with guest network tracing. Neither a fixture
pass nor a guest assertion alone promotes G1.
