# C10/C11 follow-up · Local review

**Release qualification remains open.** Run the current candidate on native Linux arm64
and run the 72-hour persistent-storage profile on both architectures. Keep the C9 integration
branch in place until the results have been reviewed.

## PR 10 after merging main

The merged candidate includes lane D's bounded retention. Its amd64 SHA-256
is `0a627652c8b54b255ac13df001d70a8d1c87473629b5c239bfe127e3427cf7ee`.
The current portable source digest is
`c4edc556bac563974a1628686f6e7bfa0b2b62261e6d0398674e09e83735c9f9`.
The [merged archive](evidence/merged/) passed the native amd64 operations
checker including five clean boots, six interrupted writes and recovery,
upgrade, service management and lingering. The standalone WAL, enrollment
and pressure fixtures use their own executables. The full scale matrix
uses the merged controller sources.

Two initial short runs failed because the harness expected an unbounded
exit history. The updated check verifies the newest 32 generation names
exactly for the embedded probe, including rejection of gaps and stale entries.
The [Btrfs smoke](evidence/merged/amd64.smoke.json) on `/var/tmp` verified
545 writes in 61.589 seconds. The [stalls profile](evidence/merged/amd64.stalls.json)
on the home subvolume verified 792 writes in 90.623 seconds through four
five-second freezes. Neither provides 72-hour evidence.

The [controlled storage experiments](storage/README.md) reproduced startup
and handshake failures. Both a delayed WAL sync and a stopped server can
cause the same handshake failure. The original incident remains unattributed.

## Historical pre-merge candidate and behavior

Blood 0.0.30 build `0d6bc40c` produced the amd64 executable
`44588bd9b6d9d58e7aba16d3657b5378fbe95b98a6068fe14b0e6c8166d0f6f3`.
The portable input digest is `69eb3ba92e436bf9c631b1df2c3d422dc31dc234303e6ac762a2bcc4ce92b9b5`.
This digest predates the current checker. Use `--require-c10` only for the
[original archive](C10-C11.md).

* The [supervisor](../../lanes/F/resilience/README.md) shares a monotonic
  deadline across command steps and discards outstanding query replies in
  order. Hung children may take 13 seconds longer to detect. The 13 synthetic
  cases exercise real sockets, timers and child processes, including fatal exits.
* The live harness compares mount identities, retains strict volume marker
  checks and waits for transient relays to drain before choosing a stall target.
  A private namespace reproduction shows how an inherited mount can disappear.
  The earlier bare assertion cannot establish which check failed.
* Pod UID lookups validate ownership at the indexed position. On capacity
  release only waiting Pods are retried in deterministic order. Both indexes
  rebuild after restore. There is no snapshot or v0 format change.

## Local evidence

[Native Q](evidence/review/amd64.q.log), [five clean boots](evidence/review/amd64.json)
and [six power cuts with recovery](evidence/review/amd64.power.log) use the same
amd64 executable as the [upgrade](evidence/review/amd64.upgrade.log),
[unit operations](evidence/review/amd64.operations.log), [manager](evidence/review/amd64.ops.log)
and [linger](evidence/review/amd64.linger.log) fixtures. The separate
[pressure](evidence/review/amd64.pressure.log), [WAL power](evidence/review/amd64.wal.log)
and [enrollment](evidence/review/amd64.enrollment.log) fixtures build standalone providers.

The [synthetic matrix](evidence/review/amd64.scale.log) passed seven driver
tests and 19 runs. At 10,000 Pods spread across 1,000 Deployments, median
replacement took 12 µs and p99 took 38 µs. With a single Deployment,
creation took 36.8 ms and replacement took 6.67 ms. Peak RSS reached 17.5 MiB
against a 64 MiB ceiling. The 300-cycle soak created 44,500 Pods and peaked at
15.4 MiB. See the [baseline and methodology](../../lanes/C/scale/README.md).
The indexes cost memory. Replacing a Pod still shifts later entries and can
be slower at 1,000 replicas. Placement still scans nodes. These shared-host
measurements cover a long-lived controller with available capacity.

The [short tmpfs run](evidence/review/amd64.stalls.json) verified 680 acknowledged
writes and 60 churn targets across four five-second freezes. Steady API p99
was 131.5 ms. The profile uses accelerated scheduling and smoke latency limits.

The [Btrfs smoke run](evidence/review/amd64.smoke.json) on the home subvolume
passed in 60.93 seconds, with 363 acknowledged writes checked against the WAL,
33 churn targets and a steady API p99 of 185.04 ms. A separate 500-write
probe on that subvolume during the run saw a median 4 KiB write plus fsync
of 3.625 ms and a maximum of 5.46 seconds. This sample cannot attribute
individual node delays to the filesystem.

Five Btrfs attempts on the root subvolume under `/var/tmp` failed during [initial startup](evidence/review/amd64.start-timeout.json),
[shutdown](evidence/review/amd64.shutdown-timeout.json), [scaling](evidence/review/amd64.scale-timeout.json)
[sandbox preflight](evidence/review/amd64.preflight-timeout.json)
and [convergence](evidence/review/amd64.converge-timeout.json).
The first two predate the relay selection change. Three TLS handshakes timed
out and one sandbox reported a 10-second startup poll timeout. None recorded
supervisor exit 70. Host I/O contention was high, and its contribution is
unquantified. Treat reliable operation under disk pressure as an outstanding
risk. Correlate future failures with filesystem sync times and node logs.

## Reproduce

Use the [local prerequisites](C10-C11.md#reproduce), an empty report
directory and the same Blood version. The reviewed run used the installed
7.2.11-arch1-1 guest kernel. For fresh runs select a matching kernel and modules.

```sh
export BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1 BLOOD_JOBS=2 LEAN_NUM_THREADS=2
blood check
blood test
lanes/C/run
lanes/C/arm64  # controller scenarios under emulation on amd64
lanes/C/live crash
sh lanes/A/run.sh
python3 -B -m unittest discover -s lanes/F/resilience
python3 -B -m unittest discover -s integration/g1
python3 -B -m unittest discover -s integration/c/endurance
python3 -B -m unittest discover -s integration/c
python3 -B integration/g1/check.py --reports integration/c/evidence/merged --require-current --single amd64
```

To regenerate the short runs independently from the repository root, set
`BIN` to the absolute path of the executable built by staging with
`integration/stage.sh` and running `blood build --offline --opt 1 -o bloodkube`
in that directory. Set `OUT` to a fresh directory.

```sh
lanes/C/offline "$OUT"
python3 -B integration/c/record.py "$OUT" "$BIN"
python3 -B lanes/C/scale/run.py --output "$OUT/amd64.scale.json"
python3 -B integration/c/endurance/endurance.py --binary "$BIN" --seed 11 --profile stalls --state-dir /tmp --report "$OUT/amd64.stalls.json"
python3 -B integration/c/endurance/endurance.py --binary "$BIN" --seed 11 --profile smoke --state-dir "$PWD" --report "$OUT/amd64.smoke.json"
```

For release evidence follow the [two-host procedure](C10-C11.md#reproduce)
with `BK_C11_ACCEPTANCE=1`. The runner now includes the short stall check
before the full endurance run. The paired checker rejects both short profiles.
