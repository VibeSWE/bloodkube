# Q · Verification of the A–F binary

The baseline at `35ec5e3` passed native verification on Linux ARM64 and AMD64. See the [follow-up](reconciliation/README.md) for the newer A, C and D heads and their separate qualification status. It verifies the single-node controller profile and runs the other four integration suites against the same executable. The executable hashes match the [I1 candidates](../c/evidence/). Q adds test infrastructure only.

| Target | Stock client | SHA-256 prefix | Evidence |
| --- | --- | --- | --- |
| ARM64 | kubectl v1.37.4 | `e40dac0dce1d` | [report](evidence/arm64.json) · [log](evidence/arm64.log) |
| AMD64 | kubectl v1.37.1 | `6e246fa1cfc2` | [report](evidence/amd64.json) · [log](evidence/amd64.log) |

## Reproduce

Use the [controller prerequisites](../c/README.md) and Python 3.10 or newer. Run from the repository root as an unprivileged user. Use a different report path for each architecture.

```sh
export BLOOD_JOBS=3 BLOOD_NO_VERDICT_CACHE=1
out="/tmp/q-$(uname -m)"
{ kubectl version --client && integration/run q --report "$out.json"; } >"$out.log" 2>&1
blood check
blood test
lanes/Q/test.sh
```

The default `integration/run` also runs Q. Pass `c`, `b`, `f`, `de` or `ae` for a focused suite. An omitted report path uses the temporary build directory. Check the archived pair with the following command, or supply two fresh reports.

```sh
python3 -B lanes/Q/pair.py --logs --arm64 integration/q/evidence/arm64.json \
  --amd64 integration/q/evidence/amd64.json
```

The pair check requires evidence from the correct target in each file. It checks workload hashes against this checkout, verifies the two live timelines, compares endpoint and WAL results with the frozen oracles and checks fault coverage. It compares normalized decisions across machines. New reports must agree on the staged Blood and C sources. Only the two archived baseline binary hashes can omit this field. PIDs, namespaces, port numbers and timing can differ.

With `--logs`, each JSON report needs a sibling file with the same stem and a `.log` extension. Capture one complete run per log, including the client version, build output and both output streams from the native gate. The check matches the target, tool versions, executable, OCI manifest, layout hashes and negative controls against the log. It checks consistency only. It cannot authenticate either file or rerun the candidate. Omit `--logs` to compare fresh reports before collecting their logs.

## What changed in review

The [original Q lane](../../lanes/Q/README.md) had a scripted host timeline, an independent Blood model and an LF-delimited file replay. The new native provider runs alongside those controls. Read `gates.<arch>.native` for observed candidate results. The separate fixture binary, empty-layer digests and scripted workload remain labeled in the report.

- **A** runs each store command in a new process. Recovery reads the real checksummed WAL. Each seed is replayed twice and has a fault-free control. The report uses S4 operation names and normalizes recovered watch records to the logical A/B log.
- **B and C** expose the Deployment, ReplicaSet, Pod and Service through the live API. Stock kubectl reads the ready EndpointSlice addresses over mTLS, observes an empty list after withdrawal and reads the replacement endpoint. The bundled client verifies the bound UID.
- **D and F** exercise plan and duplicate apply, sandbox logs, targeted API restart, worker SIGKILL and adoption, Pod replacement, retained claim contents and cleanup. The 15 observations share the guest comparator's identity and restart rules. The marker is the original Pod UID written by PID 1.
- **E** runs its network command loop in a fresh user and network namespace. Q compares all five frozen v0 endpoint replies, including duplicate and stale deliveries. The live suites separately exercise DNS, Pod IP, ClusterIP forwarding and withdrawal.
- **Packaging** checks the target ELF, loader and dependencies. The native ARM64 executable refers directly to its GNU loader. Q permits that loader only when it matches the target interpreter. The gate records the embedded OCI manifest and layout hashes and checks that the archive is present in the tested executable.

## Faults and controls

| Seed | Injection boundary | Required observation |
| --- | --- | --- |
| 0 | Discard the reply from B's successful store process | Recover A and B. Retrying B returns duplicate and leaves the WAL byte-identical. |
| 1 | Limit B's process to eight more file bytes, then sync the partial frame | The store rejects B without acknowledgment. Reopen trims to the exact A prefix and retry appends B once. |
| 3 | Normal writes and process reopen | Both operations are present with no retry. |

The native gate invokes two negative runs with the same candidate and model. One removes the ready address before sending events to E. It must fail at seed 0, action 0 with the observed prefix. The other suppresses both faults and must fail with both coverage gaps. Unexpected success, a different executable, an unrelated failure or a missing report fails the gate. Reproduce either expected nonzero exit with `integration/run q --omit-endpoint --report /tmp/missing.json` or `integration/run q --suppress-faults --report /tmp/silent.json`.

## Qualification boundary

The S4 decisions select delivery loss and a short write. The recorded power draw is retained in the token. No test cuts host power or controls kernel scheduling, real clocks or filesystem caches. The independent Lean specification passed on both targets. Blean export and correspondence with compiled Blood remain pending.

The native runs use temporary credentials and Linux namespaces. They do not establish a blank-VM install, host reboot, external test link or independent client sandbox. The [guest transport](../../lanes/Q/README.md) still requires a kernel, matching initramfs and guest observer. The standalone stock flag is a separate opt-in probe. Its pending status is independent of the integrated mTLS client. The later [G1 integration runs](../g1/README.md) qualify the packaged workload on both architectures separately.
