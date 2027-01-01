# BloodKube feasibility investigations

A single Blood executable per target should bootstrap a Kubernetes cluster with an integrated runtime, network, DNS, identity and storage. The first milestone is an offline Linux install on amd64 and arm64. The integrated candidate now runs the packaged workload in offline KVM guests on both architectures.

[Investigation briefs and handoffs](FEASIBILITY.md) describe the four independent experiments. The first three use this checkout. The replay investigation uses the Blood DST source tree. Each investigation returns its own reproducible evidence. Combining results into one candidate and signing off G0 are separate steps.

The starting package uses Blood 0.0.28. Run `blood check` and `blood test` at the root. Record any platform or toolchain mismatch with the investigation that observed it.

## Integrated providers

The [A, C and D follow-up](integration/q/reconciliation/README.md) tracks the newer local heads separately from the two-target Q baseline. It includes a managed Pod test using the combined binary and a delegated cgroup v2 scope.

[Verified G0](g0/README.md) records the initial native Linux feasibility tests. [Persistence and networking](integration/ae/README.md) describes the combined role binary, review fixes and restart test. Run `integration/ae/check` to exercise the full A and E suites on Linux.

[Runtime and networking](integration/de/README.md) adds the embedded sandbox, worker adoption, cluster DNS and local volume checks. The [supervised sandbox](integration/f/README.md) adds role selection, identity checks, mTLS and coordinated worker restart.

The [durable API](integration/b/README.md) connects B to A’s WAL and F’s mTLS supervisor. Run `integration/run b` for the stock kubectl and watch tests.

[API-driven reconciliation](integration/c/README.md) adds C to the same binary. Run `integration/run c` to deploy the packaged workload from an empty node, exercise service discovery and replace the Pod with its volume intact. Run `integration/run` for all five integration suites with one build.

[Q verification](integration/q/README.md) runs the native fault corpus and all five suites against one candidate. Use `integration/run q --report /tmp/bloodkube-q.json` to preserve a machine-readable report. The native runs and the clean-guest G1 gate are tracked separately.

[G1 offline boot and client qualification](integration/g1/README.md) passed on ARM64 and AMD64. Each installation ran the packaged workload twice, first through stock kubectl on an isolated link and then through the installed binary's embedded CLI without a NIC. Guest network traces cover installation and both lifecycles.

## License

BloodKube is licensed under the [Apache License 2.0](LICENSE).
