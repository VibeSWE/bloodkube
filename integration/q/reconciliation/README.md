# A, C, D and Q follow-up

The reconciled candidate passed native verification on Linux ARM64 and AMD64. Both builds used the same staged Blood and C sources, with digest `450f3d64bffccd2c170ee7fe0a34e4aa89b5bc2a32d0f67907a9f7191aa4feca`. Both passed the five integration suites and rejected both negative controls. The [original pair](../README.md) at `35ec5e3` remains reproducible separately. Pairing either new report with the other architecture's original report fails the source check.

| Linux build | Candidate SHA-256 prefix | Native run | Managed Pods | Local suites |
| --- | --- | --- | --- | --- |
| ARM64 | `9cf922893af6` | [Report](arm64.json) · [Log](arm64.log) | [Passed](managed-arm64.log) | [A](a-arm64.log) · [Upgrade](upgrade-arm64.log) · [C](c-arm64.log) · [D](d-arm64.log) · [Q](q-tests-arm64.log) |
| AMD64 | `14ed9d05347a` | [Report](amd64.json) · [Log](amd64.log) | [Passed](managed-amd64.log) | [A](a-amd64.log) · [Upgrade](upgrade-amd64.log) · [C](c-amd64.log) · [D](d-amd64.log) · [Q](q-tests-amd64.log) |

On AMD64, the build of `09f3777` used one Blood job, temporary memory-backed storage and a 4 GiB memory limit. The managed run produced the same binary as the native gate. The [root check](root-check-amd64.log) and [34 uncached root tests](root-test-amd64.log) passed. The standalone storage run checked 570 torn WAL prefixes and recovery across two receipt epochs.

## Changes and checks

- **A** brings in `d326413`, `987bf94` and `7fa2cac`. The store and API keep the directory lock through WAL replacement. API and controller writes use A's current receipt epoch. The API test crosses commit 1,024, reopens at revision 1,025 and deletes at 1,026. The [fault matrix](a-arm64.log) covers 570 torn prefixes, rotation crashes and two epoch transitions. The [migration test](upgrade-arm64.log) uses the earlier writer on a legacy WAL and a v1 checkpoint.
- **C** brings in `50f2dc6`. The [14 controller tests](c-arm64.log) cover cursor persistence, orphan bindings, claim changes and the older snapshot format. A pre-C4 snapshot requires a fresh authoritative list. I1 rebuilds its inventory from the API and explicitly restores the fixed claim `ns/data`. Mutable claim selection through the API remains outside this profile.
- **D** brings in `f1da6e4` and `cea27cc`. [Standalone recovery](d-arm64.log) checks anchor death, marker retention, PID reuse, readiness transitions and rejection of a legacy journal without a checkpoint. The routed test repairs a damaged reader journal and restores retired UID fences from the ordered assignment prefix. A live F worker still adopts via the anchor's pidfd.
- **Managed Pods** run through `bloodkube runtime manage`. The [combined binary test](managed-arm64.log) runs concurrent Pods, checks per-UID cgroup v2 limits, observes PID and CPU enforcement, replaces one Pod and verifies cleanup. This mode uses local probes and private claims. The API-driven profile still runs one routed Pod and checks DNS and TCP on attachment. Continuous health transitions from the local manager do not drive API readiness.
- **Q** includes `da53c87` and rejects mixed staged sources. [Host tests](q-tests-arm64.log) exercise malformed and contradictory reports. The [ARM64 report](arm64.json) and [complete log](arm64.log) cover five suites, both negative controls and the live mTLS client. The managed test produced the same executable hash as Q. The root package passed 34 tests.

## Reproduce on either native target

Use the [I1 prerequisites](../../c/README.md) and run from the checkout root. ARM64 used two Blood jobs. One job is sufficient for AMD64. Keep the JSON and log together and use a fresh output directory for each run.

```sh
set -e
export BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1 BLOOD_JOBS=2
case "$(uname -m)" in
  aarch64) arch=arm64 ;;
  x86_64) arch=amd64; export BLOOD_JOBS=1 ;;
  *) exit 2 ;;
esac
out=integration/q/reconciliation/$arch
{ kubectl version --client && integration/run q --report "$out.json"; } >"$out.log" 2>&1
python3 -B lanes/Q/check_log.py "$arch" "$out.json" "$out.log"
```

Check the pair with both logs.

```sh
python3 -B lanes/Q/pair.py --logs \
  --arm64 integration/q/reconciliation/arm64.json \
  --amd64 integration/q/reconciliation/amd64.json
```

The source digest covers the names and contents of staged Blood and C files. Architecture-specific OCI payloads, headers, toolchains and vendor libraries are outside this digest. The checker compares binary and OCI hashes with each target's own log. The checker cannot authenticate provenance.

For focused tests run `blood check`, `blood test`, `sh lanes/A/run.sh`, `python3 -B lanes/A/upgrade.py`, `lanes/C/run`, `lanes/D/run.sh`, `integration/run managed` and `lanes/Q/test.sh`. The managed tests require a systemd user manager and delegated cpu, memory and pids controllers.

## Remaining work

The x86 KVM power-cut harness is included. It was not rerun on ARM64. The native tests use Linux namespaces and temporary credentials. The later [G1 runs](../../g1/README.md) cover clean installation, reboot and client observations. Blean correspondence remains pending. Existing D directories with a journal and no checkpoint require migration or a fresh slot before use.
