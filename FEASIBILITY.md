# First assignments and interfaces

G0 passed on native Linux ARM64 and AMD64. See the [combined feasibility report](g0/README.md) for evidence and the limits of this result.

Start S1–S4 together. Each owner publishes a reproducible result and a small fixture the next owner can run. These are proposed work packages. No code or CI run is implied by a row in the plan.

### S1 · Host build

**Release engineering** · Can start immediately

Pin the Blood toolchain and produce one executable for each Linux architecture. Check re-exec, service restart, file sync, supported TLS provider linkage and offline loading.

**Pass when** — Publish both build manifests and a clean-host trace with no helper executables or runtime downloads.

### S2 · OCI spike

**Runtime** · Can start immediately

Embed the architecture-specific test image, start it in a namespace with a cgroup budget, capture logs and interrupt its supervisor.

**Pass when** — Demonstrate process ownership, reattachment, exit reporting and cleanup without an installed runtime.

### S3 · Contracts

**API and integration** · Can start immediately

Pin the initial Kubernetes schema and define the smallest versioned request, event, identity, workload and host service interfaces. Publish good, duplicate and stale inputs.

**Pass when** — Independent producers and consumers agree on the same golden fixtures, including failure behavior.

### S4 · Replay lab

**Verification** · Can start immediately

Inventory Blood DST and Blean against the selected toolchain. Create a fault trace, an upstream comparison fixture and clean Linux VM recipes.

**Pass when** — Replay a dropped reply and a torn write twice with identical observations. Record any missing provider hooks and a tested adapter.

### G0 · Feasibility

**Integration** · Requires S1, S2, S3, S4

Combine the four spike reports, freeze contract v0 and record all platform gaps. Require an owner and reproducer for each unsupported primitive.

**Pass when** — Both architectures run the embedded probe, the selected TLS provider links, fixture tests pass and the replay harness observes its injected fault.

## First integration meeting

Bring the two Linux build manifests, a runtime restart trace, paired fixture results and one replayable failure. Record the exact Blood compiler, Blean translator and DST revision or adapter used. Record the kernel features, linked libraries and tested host service manager. Resolve the following choices before treating G0 as passed.

| Decision | Decider | Acceptance rule |
| --- | --- | --- |
| Self-contained TLS and host bindings | S1 with F | The selected maintained provider links into both artifacts and passes positive and negative connection tests. Record the update and review plan |
| Runtime lifetime | S2 with D | Kill the worker while the probe runs. If logs or exits disappear, isolate the anchor and re-run before choosing the process layout |
| Common wire baseline | S3 with B | Pin 1.37.3 for the first comparison. Digest the input schema and generated golden data. Do not mix the 1.38 schema into this run |
| Determinism boundary | S4 with Q | List supported disk, time, random, delivery and scheduling controls. Record any uncontrolled effects. A reproduced model-only failure cannot certify a production path |

The four spikes may use separate minimal entry points. S1 and S2 must also link their outputs into **one** candidate on both architectures before G0. If an OS binding is missing, isolate the smallest failing example, assign it to S1 and continue side work against fixtures. Never erase the missing binding from the readiness checklist.

## Contract pack v0

Names below describe proposed interfaces. The common pack contains data formats, expected errors, sample inputs and outputs, and consumer tests. Implementations remain in the owning area.

| Interface | Producer → consumers | Required fixture pair |
| --- | --- | --- |
| Build manifest and role plan | F → D, E, Q | Fresh combined install and repeat install with mismatched cluster ID |
| Store transaction and list cursor | A → B | Conditional put and consistent list followed by compacted watch resume |
| Resource and watch envelope | B → C, D, E | Pod assignment, status and deletion with UID reuse under the same name |
| Identity and authorization decision | F → B, D | Allowed access to assigned Pod and denied access to another node's Pod |
| Desired Pod and observed attempt | C via B → D | Two deliveries of one assignment and a late exit from a replaced attempt |
| Sandbox network request and lease | E → D | Repeated add returns the same address. A stale delete leaves the new lease intact |
| Endpoint projection | C via B → E | Ready, terminating and deleted endpoints with a stale replay |
| Workload fixture and replay trace | Q → all | Embedded OCI digest per architecture, seed, explicit actions, cut point, outcome and coverage |

For each pair, capture **input, output, durable effects and retry behavior**. The consumer should run the same assertions against its temporary adapter and the provider implementation. A change to meaning requires the producer and affected consumers to update the version and both fixtures together.

## Keep parallel changes independent

- S1 owns the initial workspace, toolchain lock and packaging. F takes over the entry point and service installer. Other streams register modules through the agreed composition interface.
- S3 owns the first contract pack. B owns subsequent generated schemas and API types. Regenerate from the pinned description instead of editing generated files.
- Q owns fixtures, shared CI entry points and evidence format. Individual streams own their test suites and write into separate output directories. Integration owners replace one fixture at a time.
- Use a short change per packet. Declare the input contract revision and the consumer checks on every handoff. On failure, attach the smallest failing trace and return the issue to the producer of the first divergent result.

If only two people are available, pair S1 with S2 and S3 with S4. After G0, keep the real-host work moving alongside the API path. With enough capacity, assign one owner per lane and rotate integration duty across I1–I3. These roles describe responsibility, not staffing requirements.
