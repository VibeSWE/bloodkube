# C11 · Controller scale and sustained churn

The results and findings below describe the C11 baseline. The [indexed controller results](../../../integration/c/REVIEW.md) include the updated full matrix, index checks and remaining costs.

Synthetic watch events drive the unmodified `control.blood` and
`projection.blood` in one process. The driver acts as API server and node agent.
It does not use HTTP, the WAL, kubelet, containers or a network.

```sh
python3 -B lanes/C/scale/run.py --quick                     # under a minute
python3 -B lanes/C/scale/run.py --output /tmp/c11.json      # a few minutes
```

Linux and Python 3.9 or later. Set `BLOOD` to choose a compiler. The runner
stages sources in a temporary directory, runs the tests uncached, builds
`--release`, runs each case in a fresh process and removes the stage. It exits
nonzero on any failed check, or if the controller sources change during the run.

## Method

`spread` uses 10 replicas per Deployment. `single` puts every Pod in one
Deployment. Nodes hold 110 Pods, with one node per 100 Pods plus one spare.
Each cycle makes up to 20 operations in a fixed order: replace a lost Pod, scale
down 20% and back, delete and recreate with a new UID, or delete and add back
after tombstone collection. Operations on a currently absent workload are skipped.

Each latency is the time for one operation on one workload, with no other
operation queued. Create runs from the Deployment event until every route is
published. It includes the driver's own work and a duplicate of every assignment
and readiness event. It excludes queueing, network, disk and container start.

The process aborts on any failure of these conditions:

- Each duplicate is rejected, as is a newer assignment for a retired Pod UID.
- An audit after create, resync, restore, twice per cycle and after cleanup finds
  one Pod per slot, unique UIDs, correct owners and routes, no leaked binding,
  correct node counts within capacity and an empty queue.
- Creates and binds equal the exact number the operations require.
- Collection leaves one cursor per live Pod and one row per live Deployment.
- Cleanup leaves no rows, bindings, usage, cursors, pins or queued work.

Five tests check the audit, four of them by corrupting state. The runner also
requires identical counts across repetitions, peak RSS of at most 64 MiB and, with at least
20 memory samples, second-half RSS within 10% of the first-half maximum.
Each process has a 1 GiB address-space limit and a 120 s CPU limit.

## Results

All cases passed. Values are medians of three runs, except the single soak run.
Latencies are wall time. Peak RSS is the highest of the runs.

| Case | Cycles | Pods created | Create p50 / p99 | Replace p50 / p99 | Churn Pods/s, wall / CPU | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|
| spread 100 | 2000 | 220,100 | 20 / 75 µs | 10 / 19 µs | 279,072 / 380,987 | 3.0 MiB |
| spread 1000 | 500 | 58,500 | 17 / 70 µs | 74 / 1,143 µs | 32,917 / 64,044 | 3.6 MiB |
| spread 10000 | 60 | 16,900 | 31 / 79 µs | 2.0 / 31.5 ms | 1,610 / 3,038 | 14.3 MiB |
| single 100 | 2000 | 370,600 | 0.30 ms | 41 / 63 µs | 398,848 / 470,923 | 3.0 MiB |
| single 1000 | 100 | 186,025 | 8.4 ms | 0.33 / 3.2 ms | 72,906 / 134,788 | 3.3 MiB |
| single 10000 | 3 | 74,001 | 620 ms | 10.4 ms | 7,093 / 16,673 | 14.3 MiB |
| soak 10000 (spread) | 300 | 44,500 | 32 / 685 µs | 2.7 / 134.5 ms | 677 / 2,263 | 14.4 MiB |

Cells with one latency have one sample per run. Initial creation of 10,000 Pods
took 47 ms spread and 620 ms single. Snapshot, restore and drain at 10,000 took
18 ms spread and 30 ms single. The soak churned for 51 s. Its second-half RSS
maximum equaled the first-half maximum.

The [JSON](evidence/amd64.json) has every run, latency percentiles, CPU time,
memory samples and source hashes. The [log](evidence/amd64.log) is the
runner output.

## Findings

- **Removing one Pod costs time proportional to the whole cluster.** When a
  drain releases any binding, `drain` calls `place` for every Pod. In `spread`,
  replace p50 rises from 10 µs to 2.0 ms between 100 and 10,000 Pods. Creates,
  which release nothing, stay at 17–31 µs. Retrying only unbound Pods would avoid
  the scan. C11 does not change production code.
- **One large Deployment costs quadratic time to become ready.** `resource` and
  `endpoint` search the Deployment's Pod list for each event. Creating 10,000
  Pods in one Deployment took 13 times as long as in 1,000 Deployments. An index
  by UID would avoid the search.

These causes come from reading the code and the scaling pattern, not a profile.

## Limits

- The host was busy with unrelated work, with load averages of 65–76 on 20
  CPUs (i9-13900HK). Wall times and especially p99 and maximum values include
  that contention. Use them for scaling, not as a capacity or latency target.
- CPU time comes from `/proc/thread-self/schedstat` and lags by up to a few
  milliseconds. Ignore it for short phases.
- Blood 0.0.30 build `0d6bc40c` compiled this standalone driver. Its
  executable is separate from the combined C9 node.
- `single 10000` has one to three samples per operation per run and no memory
  plateau check.
- All Pods become ready and capacity is always available. Volumes, claim pins,
  node failure, saturation, concurrency and arm64 are not covered.
- The production adapter rebuilds one workload with `listed_plan` on each pass.
  These results cover the long-lived controller, not that adapter or the API.
