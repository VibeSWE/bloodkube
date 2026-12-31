# S3 contract pack v0

This is an isolated feasibility comparison. The Python producer models one fixed stream per interface. Blood decodes inputs and frozen responses separately and checks the transitions without calling Python. Both use the repository root as the Blood test working directory. No package or toolchain changes are required.

## Reproduce

Run from the repository root with Blood 0.0.28 on PATH. On this Mac the executable is `$HOME/.blood/bin/blood`. These are also the verification commands for a Linux host with the same compiler.

```sh
blood --version
blood check
BLOOD_NO_VERDICT_CACHE=1 blood test -k s3 --engine native
BLOOD_NO_VERDICT_CACHE=1 blood test
blood lint
cd investigations/s3
python3 -B extract.py | diff - schema.json
shasum -a 256 -c SHA256SUMS
python3 -B check.py
scratch=$(mktemp -d)
python3 -B produce.py "$scratch"
python3 -B check.py "$scratch/lease.json"
python3 -B check.py "$scratch"
```

The last two commands compare a single named provider response or all eight responses. Substitute your adapter's output path. JSON whitespace and key order may differ. The no-argument check verifies frozen hashes, regenerates twice in scratch space, compares exact bytes, checks S4 and OCI data, then corrupts a scratch lease result. With no local IR it explicitly skips raw extraction. Run the extraction command separately to require source verification. SHA256SUMS covers both sides of all pairs and both reference inputs. Change semantics only with a coordinated version bump, reviewed input and output changes, and refreshed digests.

## Owner handoff

For each row use `inputs/NAME.json` in order from empty state and compare against `golden/NAME.json`. Run `blood test -k "s3 NAME" --engine native` from the root. Input arrays inherit v0 from the pack. Output `version` must equal the shared FIXTURE_VERSION. Row i maps to results[i]. A trace row starts a fresh run.

| NAME | Producer → consumers | Expected and observed in the model |
| --- | --- | --- |
| build | F → D, E, Q | Install combined role once, repeat without writes, reject blue cluster while retaining red. |
| store | A → B | Create at expected revision 0, replay request a, conflict on another create. List one=revision 1, update to 2, compact to 2, expire resume from 1. |
| resource | B → C, D, E | Assign u1, accept Running once, delete, reuse ns/p with u2. Even a newer delete for u1 leaves u2. |
| auth | F → B, D | Trusted node n1 may get its assigned Pod twice. Deny the replacement assigned to n2. |
| attempt | C via B → D | Duplicate assignment starts nothing. Attempt 2 replaces 1. Later exit of 1 leaves u1/2 active. |
| lease | E → D | Same add returns 10.0.0.1. Replace with s2, keep 10.0.0.2 on late s1 delete. |
| endpoint | C via B → E | Route ready once, withdraw on terminating, retain deletion watermark 3 against replay of revision 1. |
| trace | Q → all | Both crash windows and clean control recover to A then B exactly once. |

### Internal conventions

`code` is a closed v0 outcome checked by s3_valid_result. `value` carries the retained identity, cursor, list snapshot, decision subject or route as shown in the pair. `effect` records the intended durable delta, with an empty string for no mutation. A start or bind replaces the prior desired record. Endpoint effects retain the watermark even with no route. `retry` is none for terminal outcomes including duplicates, reread for conditional conflict (submit a new request), relist for expired watch (resume from the fresh snapshot). Reuse a request ID only for identical content. Unknown commit outcomes retry the same ID. Trace retry records the action actually taken.

The store uses one key, monotone local revisions, an inclusive compaction floor for valid cursors and a list snapshot at the current revision. Equal event revisions mean identical redelivery. A Pod key can be reused, its UID identifies one lifetime. Attempts increase per UID on the assigned node. Lease identity includes the sandbox. The node principal and assignment are trusted inputs. The adapters cover only these sequences, without authentication, multi-key transactions, concurrent writers, arbitrary operations or persistence.

### Schema boundary

RustKube revision supplied as `77df699cc8fa13cb435c035fc19dd1678015bed1`, path `apigen/ir/v1.37.3`. The four original byte hashes and all selected JSON names and protobuf tags are in schema.json. extract.py reads `~/.local/share/bloodkube/inputs/<revision>/<path>` or an explicit directory, checks each SHA-256 before parsing, selects messages by name and projects fields by json and tag. The selected names and expected tags came from the task. To reproduce from a read-only checkout replace the extraction step with:

```sh
rev=77df699cc8fa13cb435c035fc19dd1678015bed1
ir=$(mktemp -d)
for file in meta_v1.json core_v1.json discovery_v1.json apps_v1.json; do
  git -C "$HOME/Projects/rustkube" show "$rev:apigen/ir/v1.37.3/$file" > "$ir/$file" || exit 1
done
python3 -B extract.py "$ir" | diff - schema.json
```

For a wire adapter split ns/p into metadata.namespace and metadata.name, use metadata.uid, map assignment to spec.nodeName and status to status.phase. Kubernetes metadata.resourceVersion and ListMeta.resourceVersion are opaque strings. A owns their translation to internal cursors. EndpointSlice endpoints use addresses and conditions.ready/terminating. Deletion is an event. Fixture state, revision, attempt, sandbox, principal, effects, retry and trace fields belong to the internal model. No Kubernetes JSON codec, protobuf serialization, defaulting or full schema validation was tested.

### S4 comparison

s4.json transcribes the supplied VibeSWE/blood-dst example at `18df8e682d66eecf986fc8a2c6e5481697f0b80d`, `examples/bloodkube-s4/traces.json`. It supplies the common actions, draws, cut labels and observation oracle. The mapping is provisional. Seed and power draw identify a recorded case. The explicit cut selects stable bytes. Newlines commit records. The recovered mask counts A as bit 0 and B as bit 1 before retry.

* Seed 0, cut 1, power 700 recovered mask 3. Lost reply after sync led to dedup and acknowledgement without append.
* Seed 1, cut 2, power 519 recovered mask 1. Trimmed the trailing B byte and synced B once on retry.
* Seed 3, cut 0, power 561 recovered mask 3. Both acknowledgements preceded restart, with no retry.

All ordered observations, tokens, masks and final WAL matched twice. Each run ended with `A\nB\n` and total 2. The embedded OCI manifest and config strings in golden/trace.json are synthetic empty-layer Linux amd64 and arm64 fixtures. Hash the UTF-8 string contents without trailing newlines. They exercise digest handoff only. S2 must supply runnable probe images.

## Local evidence and limits

MacBook Pro, macOS 26.6.2 (25G83), Darwin 25.6.0 arm64, Python 3.9.6. `blood --version` reported `blood 0.0.28 (#43475fb3, store vintage #b6a0044a)`. Compiler binary Mach-O arm64, native test target macOS arm64. Commands above used the installed compiler via PATH.

* Compile-only check passed. Lint returned zero findings. Native focused run executed 9/9 passing, full default run executed 10/10 passing with verdict cache disabled.
* All four local IR digests and selected tags matched, extraction diff empty. No checkout at ~/Projects/rustkube for an independent Git cross-check. All 18 frozen file digests passed.
* Two generated packs matched byte for byte. Both adapter comparison commands passed. Changing the stale lease effect to release s2 produced the expected `lease.json: incompatible v0 output`. Blood independently rejected stale mutation and expired-without-relist.
* No blocking local check. Trace and durable effects are simulations. No actual disk fault, network, clock, scheduling, DST token execution, Blean translation, runtime, host install or Linux target was exercised. This does not establish G0.

Next, A and B can run the store adapter against the same list and compaction sequence. Q can compare actual S4 observations with s4.json and F/D/E can replace individual model responses using the single-file comparison.
