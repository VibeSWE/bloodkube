# A and E integration review

[D/E integration](../../integration/de/README.md) extends the common staged binary with the runtime. The current build also needs a static libc development archive for its embedded workload.

The integration branch combines A at `4551214` and E at `807432f` with verified G0 at `2136dee`. The G0 experiments and frozen S3 inputs are unchanged. The [ARM64](evidence/arm64.log) and [AMD64](evidence/amd64.log) runs cover the provider changes in this branch.

## Reproduce

On Linux as an ordinary user, run from the repository root with the tools and namespace support listed in [E](../../lanes/E/README.md) plus GCC and the [A](../../lanes/A/README.md) prerequisites.

```sh
integration/ae/check    # root, strict C checks, fault matrix, portable E, live E and combined
integration/ae/run      # just the combined build and both live phases
```

The stage script copies the two providers into a disposable Blood package, grants their combined FFI allowlist and selects one entry point. Both roles use the same executable per architecture. The store role consumes an S3 command array for a private directory. The network role serves line-framed updates in an isolated network namespace. Only the test runner creates namespaces. The build uses offline mode and optimization level 1 to avoid the Clang vectorization warning seen at higher levels.

## What the review changed

- Reproduced a stale backend after deleting and recreating a Service of the same name. Deletion now retires ready members while preserving their revision fences. The portable and live tests require a newer ready event before traffic can resume.
- Reproduced a failed release when the sandbox namespace disappeared before explicit deletion. A confirmed missing device now satisfies release. Other link errors still fail. The runner verifies immediate address reuse, explicit cleanup and EOF cleanup with a live link.
- Separated the two main functions from their provider loops. The store driver validates arguments and decodes the batch before opening the WAL. Invalid invocation and malformed input leave no file behind. Network cleanup is deferred across returned errors.

## Store to network handoff

The Python adapter in replay.py temporarily supplies the API boundary. It starts the real Blood store afresh on every operation, uses the store revision as the resource revision, and delivers the returned watch events to the running network role. The first phase checks a create, duplicate retry, stale CAS rejection, DNS, successful TCP forwarding and compaction. A second fresh network namespace starts with no projection. An expired cursor forces a list from the recovered WAL. Forwarding and DNS resume, then deletion withdraws the endpoint and Service in order. Both phases run real veth, policy, DNS, TCP and cleanup assertions.

The adapter covers two known keys. B and C still own resource decoding, identity and actual watch delivery. The model has no Service UID for distinguishing arbitrarily delayed activity from previous generations. D must supply real sandbox owners. F owns supervisor composition. The network role still uses a two-slot IPv4 topology, one VIP, synthetic policy and synchronous DNS. The single-voter WAL has a 16 MiB cap and no checkpoint rotation. Compaction bounds watch history only. These tests exercise process restart and network reconstruction, with no claim of live lease adoption, VM reboot, multi-node consensus or G1 acceptance.
