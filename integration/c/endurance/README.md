# C11 · Endurance of the combined binary

Runs one prebuilt `bloodkube` as `start --controllers` in disposable user, PID,
mount and network namespaces. The API, controllers, sandbox, network role and
WAL are the real ones. The harness is PID 1 there, so leaked processes are
reparented to it. Nothing is rebuilt or patched.

**The 72 hour acceptance has not been run.** The archived passes are short smoke runs.

## Run

Needs an ordinary user, unprivileged user namespaces, Python 3.14, `unshare`,
`ip` and `openssl`. From the repository root:

```sh
# About a minute. Any duration is allowed, and none can qualify C11.
python3 -B integration/c/endurance/endurance.py --binary PATH/bloodkube --report /tmp/c11-smoke.json
# 90 seconds with the five-second freezes used during acceptance.
python3 -B integration/c/endurance/endurance.py --binary PATH/bloodkube --profile stalls --report /tmp/c11-stalls.json
# 72 hours, fixed. Use a quiet host, a local disk and no suspend.
python3 -B integration/c/endurance/endurance.py --binary PATH/bloodkube --profile acceptance \
    --state-dir /var/tmp --report /var/tmp/c11-amd64.json
python3 -B integration/c/endurance/gate.py /var/tmp/c11-amd64.json --require-acceptance --sha256 DIGEST
(cd integration/c/endurance && python3 -B -m unittest test_gate test_cleanup)
```

The stalls profile pauses traffic briefly to identify the network role after
temporary Service relays exit. Traffic resumes for the measured freeze. Both
short profiles are ineligible for acceptance. The checker requires one stall
measurement per injection, one observed endpoint target per churn operation,
one durability check per API or cold restart plus shutdown, and a WAL frame
or covering checkpoint for every acknowledged write. Missing resource growth
measurements fail the check.

The exit status is zero only for a pass. An existing report is never
overwritten. SIGINT or SIGTERM ends the run and still writes a failing report.
Node state is deleted afterwards unless `--keep` is given, which also keeps
its disposable keys. Run acceptance once per architecture.

## What is exercised

| Area | Method |
| --- | --- |
| Churn | Rotates Pod replacement, Service recreation, scale to zero and back, and Deployment recreation |
| Restarts | Graceful API and worker restarts, and SIGKILL of the API, worker and supervisor. API kills, and every second supervisor kill, land at a seeded instant up to 400 ms after a Pod deletion is acknowledged |
| Slow actuator | SIGSTOP of the real network role or anchor while a Service deletion needs it, then SIGCONT. The gate requires the stall to be seen at the API and to end with the fault |
| API latency | A GET every 50 ms over new mTLS connections, grouped by phase. Requests queued behind a slow one are counted, so a stall is not hidden |
| Stale UIDs | UIDs are revisions, so one watermark fences all retired Pods. Every Pod and EndpointSlice read, watch event and byte served through the ClusterIP is checked. Deletes with the old UID must fail |
| Acknowledged writes | A separate writer updates 16 unmanaged Pods. After each API or supervisor restart, every acknowledged object must match the API. Each acknowledged revision is also looked up in the WAL by an independent reader. Only the single unanswered write may go either way |
| Plateau | RSS, anonymous memory, FDs and threads of each role with traffic paused. Growth compares the last and first quarter after warm-up, over the run and within each long-lived process |
| Orphans | Exactly six processes when serving and three when scaled to zero. Also checks addresses, routes, rules, mounts, files, the newest 32 attempts and the retained marker |

Limits and schedules are in [gate.py](gate.py). Smoke latency limits are loose
because it runs on shared hosts. Acceptance requires steady p99 under 250 ms,
at most 8 MiB growth, at most 4 FDs of movement (dropped watchers are closed on
the next write), at least four WAL rotations and 80% of each scheduled event.

## Evidence

The report holds the binary and harness digests, host, seed, events, latency,
checks, plateau summaries, verdict and every unmet condition. The `.jsonl`
beside it is written as the run proceeds and survives a crash. `gate.py`
judges stored reports with its own limits and ignores the copy in the report.

All runs used amd64 binary `b1d00e7a…dc40`, the C9 candidate, on a shared host
with a load of about 70 on 20 CPUs.

- [smoke.json](evidence/smoke.json) and [progress](evidence/smoke.jsonl): final harness, state on tmpfs.

- [disk-smoke.json](evidence/disk-smoke.json) passed on btrfs in 63.391 seconds.
  All 254 acknowledged writes were checked against the WAL. Steady API
  p99 was 194.29 ms. There were five injected stalls and three cold restarts.

Development runs also failed. Each report identifies its harness revision.
The worker-readiness failure used the same driver as the successful runs.

- [Worker readiness](evidence/fail-worker-ready.json), tmpfs. The supervisor exited 70 during
  scale-up. The timing fits the 5 second child readiness limit in `fh_start`. The cause of the
  slow probe is not established.
- [Disk drain](evidence/fail-disk-drain.json), btrfs. The supervisor exited 70 just after the
  sandbox was retired, which fits the 5 second limit in `drain_anchor`. An earlier disk run
  exceeded the 8 second sandbox start limit.
- [Cleanup assertion](evidence/fail-marker.json), tmpfs. Earlier notes blamed the volume marker.
  The evidence does not show that. The report has no message and its harness revision was not kept.
  Counters place the failure in the last cleanup, after the process and network checks. Judging by a
  stored revision from minutes later, two checks there could fail without a message: the marker, which
  gained its message after this failure, and a count of every mount in the namespace. The count was unsound. The namespace inherits the
  host's mounts, and when the host removes a mountpoint directory the kernel detaches it there too.
  `test_cleanup.py` reproduces this without the node. **Most likely cause, not proven.** Nothing in
  the report shows a changed marker, and the marker check is unchanged.

Mounts are now compared by identity. Any added or altered mount fails, as does losing one that holds
the state or `/proc`. Other inherited mounts that the host removes are counted as `host_unmounts`.
The old count could also miss a leak when the host removed a mount at the same time. Assertions
without a message now report their source line.

The original supervisor could exit during a slow step. See the [updated limits](../../../lanes/F/resilience/README.md). This harness has no
service manager to restart it, so any such exit fails the run.

## Not covered

- Process loss only. SIGKILL keeps the page cache, so this does not show that
  data reached the disk. See the power cuts in [C9](../C9.md).
- The WAL reader checks framing and content, not CRC32C.
- SIGSTOP covers Service programming. Slow sandbox start or stop is not injected.
- Smoke cannot show a 72 hour plateau, and does not reach a WAL rotation or receipt expiry.
- The profile has one node, one replica, one Service and the embedded probe. No cgroup limits apply.
- The test issuer signs for the whole run, so certificate renewal is not exercised.
- Worker exits outside an injected fault are seen only if the supervisor gives up.
- The embedded probe reaches the 32-record retention limit before the 64 KiB byte limit. Total disk use is recorded.
