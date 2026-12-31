# BloodKube S4 replay lab

Subject VibeSWE/blood-dst at `ccf7fa6d087e6a02ff850b12426aad20fa4f8829`.
This is one feasibility experiment. It gives no G0 signoff.

Run from the checkout root with Blood, a compatible native Clang and Python 3.

```sh
blood --version
BLOOD_NO_VERDICT_CACHE=1 examples/bloodkube-s4/run.sh
./check.sh
```

The focused runner copies the current library and example into a disposable
workspace. Blood requires both ends of a path dependency to be members of
one workspace. A nested workspace alone gives “dependency 'dst' at '../..'
does not resolve to a workspace member”. Staging keeps the main workspace
unchanged. Root checks alone therefore skip S4.

## Results and scope

Local Linux amd64, Blood 0.0.28 (#3abe2157, store vintage #0a10e4f8),
explicit executable target `x86_64-unknown-linux-gnu`, native host tests.
Clang 23.1.3 reports a vectorization warning through Blood at optimized
settings. The focused build uses `--dev`. No release validation.

* Compile only — `blood check --all-errors` succeeded in both workspaces.
* Native — `blood build examples/bloodkube-s4 --dev --target x86_64-unknown-linux-gnu -o "$tmp/lab"`,
  Python comparison and `blood test examples/bloodkube-s4 --engine native`
  succeeded in staging, 5/5 tests. Root `./check.sh` passed including
  `blood lint`, ledger build, `blood test` (21/21), tools, live, quick,
  mutants and plant. These are separate regression checks.
* Simulated — each seeded recording matched two strict in-process replays
  on ordered events, recovered membership, fault flags and final bytes.
  The Python check also compared the recording and two fresh native processes
  per token against the stored observations. All three matched.

| Seed and draws | Expected after crash | Observed retry |
| --- | --- | --- |
| 0 / 1,700 | A and B stable, B reply dropped | mask 3, B already present, ack without append |
| 1 / 2,519 | acknowledged A and incomplete B | mask 1, trim B byte, append B once and ack |
| 3 / 0,561 | both acknowledged | mask 3, no retry, neither coverage predicate satisfied |

The fixed input has two distinct operations adding one each. Membership
bits 0 and 1 represent A and B. The value is the number of set bits.
The records are ASCII IDs terminated by LF. All runs require exactly
`A\nB\n` at the end, so duplicate physical appends also fail. The
pre-crash mask is an oracle only. Recovery reads the disk and accepts
only the two images possible at these cuts, rejecting a missing or
corrupt prefix. No general WAL parser, payload changes, concurrent writers
or arbitrary corruption are modeled.

The local delivery adapter in `attempt` withholds the success response
after sync. Only an unanswered request retries. The clean control permits
delivery and rejects coverage for both faults. For the torn case the
adapter syncs just the first byte of the final frame and calls power loss
before the delimiter. The observed surviving fragment drives truncation.
This deliberately removes dependence on random unsynced-byte survival.
The power seed goes to the disk even though all issued writes are synced.
This tests simulated restart semantics only. It establishes nothing about
kernel flushes, hardware, actual packet loss or process death.

## S3 handoff

`traces.json` targets shared feasibility fixture v0. No canonical schema or
fixture was found in the checkout or local project search. The field mapping
is provisional and conformance is unverified. The common input and action
list apply to every case. Tokens encode suite, seed and both bounded draws.
With the staged binary, run e.g.
`S4_REPLAY=bt1_2_s4_0_1_700 "$tmp/lab"`. The token supplies decisions
directly. Output columns are seed, cut, power seed, recovered mask,
comma-separated events and token. `compare.py` automates this inside
`run.sh`. S3 should preserve order, compare the pre-retry mask separately
from the final WAL and treat a missing response as unknown outcome.

## Surface inventory

The checkout supplies DST. The additional std inventory is from local
Blood source at `c1c23e0af0bb68928535a736605278bd9e551c24`. Only the
surfaces used above were exercised for S4 on the installed release.

| Concern | Surface and limit |
| --- | --- |
| Decisions and RNG | `std.tape.fresh`, `Tape.pick`, `used_draws`, `replaying_strict`, `check_exact` and token encode/decode used here. `std.sim.SimRandom` and `Gen.FromTape` can share TapeCtrl. |
| Scheduling | DST calls a supplied `Model.run`. The model can choose runnable actions by tape. `std.tasks.Tasks.Deterministic` supports VM fibers and native inline forks. No transparent replay of arbitrary OS scheduling identified. S4 serializes one cut choice. |
| Time | `std.sim.SimClock`, ClockCtrl and `Env.advance_ns` provide controlled time. No timeout clock needed here. |
| Transport | `std.sim.SimNet`, SimPoll, Env partitions, healing and net faults operate below application replies. S4 drops one logical response directly. |
| Storage | `dst.disk.FromNow` with `std.sys.SimFs`, reset and power_loss used here. Disk faults include short writes, EIO and space limits. count_edges and edges support cut sweeps. |
| Trace and reduction | `dst.Trail`, `dst.check.repeats`, `dst.check.shrink` with `std.tape.ShrinkCursor`, and `dst.back.onwards` for branching. No failing invariant to minimize here. Only the ordered S4 events are exported. |

Host scheduling, runtime allocation, wall time and stdio remain uncontrolled.
They do not select transitions. The runner explicitly sets or removes the
replay environment variable. No cross-version or cross-architecture equality
has been established.

## Upstream comparison and proof boundary

`kubernetes.json` records the locally cached Go module origins and a
conditional ConfigMap update vector. Source inspection only. The registry
allows unconditional updates for omitted versions here, so supply the
nonzero version returned on create. In an isolated 1.37.3 test server with
an empty default namespace and no competing writers, append the item suffix
to the collection for PUT and GET. Substitute the captured version as an
opaque string. Record the first response at the harness only. Compare the
second response and final data to the fixture, ignoring generated metadata.
The expected stale-write conflict differs from S4's successful duplicate
ack. Reconcile by reading back lastOp and value before reporting success.
Both should have one effect. This is no claim of upstream idempotency by
operation ID. No server comparison was executed.

Read-only Blean inspection at `66c6778a70dceb5f90263c1ce1624284c0e3283d`.
`translate.sh` uses the custom blood-blean compiler with `build --emit ir`,
the exporter’s `blean.bir.json`, selection via translate.args and the Lake
blean executable to produce Lean. `lean/Blean/Translate.lean` handles integer
BitOr, and Runtime, Machine and Lemmas supply semantics and proof support.
An ordinary release LLVM IR build alone does not establish that translation.
Select the pure `s4.commit` first, then prove termination without traps,
idempotence for a repeated ID and preservation of the other bit against a
two-element set specification. This excludes encoding, recovery, disk,
reply delivery and compiler correctness. No S4 translation or proof run.
Compatibility of that exporter with this compiler remains open.

## Future clean VM run

Use separate fresh Linux GNU guests with matching native Blood 0.0.28,
Clang, Python 3, a writable temporary directory and this exact checkout.
Use an ordinary account. No guests were provisioned or tested here.

```sh
# amd64 guest
test "$(uname -sm)" = "Linux x86_64" && blood --version &&
  BLOOD_NO_VERDICT_CACHE=1 examples/bloodkube-s4/run.sh && ./check.sh

# arm64 guest
test "$(uname -sm)" = "Linux aarch64" && blood --version &&
  BLOOD_NO_VERDICT_CACHE=1 examples/bloodkube-s4/run.sh && ./check.sh
```

The runner selects x86_64-unknown-linux-gnu or aarch64-unknown-linux-gnu.
Record toolchain IDs and compare all three token lines byte for byte.
Missing native tools block that lane. Next obtain the shared v0 schema,
validate the S3 mapping, and run these guests before integrating the
upstream vector.
