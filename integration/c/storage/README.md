# Storage timeouts · Controlled sync delay

Delays one `fsync` in the unmodified `bloodkube` and checks whether the timeouts
in [REVIEW.md](../REVIEW.md) follow. The tests preserve the production limits.

```sh
cd integration/c/storage
BK_STORAGE_BINARY=/absolute/path/bloodkube BK_STORAGE_REPORT=/tmp/storage.json \
    python3 -B -m unittest test_storage
```

Takes about 20 seconds as an ordinary user. Needs the
[endurance prerequisites](../endurance/README.md#run) and a C compiler. Without
`BK_STORAGE_BINARY` the seven node tests are skipped and only attribution is tested.

`delay.c` is an `LD_PRELOAD` shim. It logs the start, end, role and file of every sync,
and holds the chosen one before calling the real `fsync`. Signals other than SIGKILL wait,
as they normally would for a process blocked in the kernel. State is on tmpfs by
default, so the injected delay is the only slow sync.

A timeout is blamed on storage only if the process that owed the reply spent at least
90% of the expired window inside syncs.

| Case | Delay | Result | Blamed on storage |
| --- | --- | --- | --- |
| `control` | none | Passes | no |
| `wal-short` | 2 s, WAL | A read waits 2 s and succeeds | yes |
| `wal-timeout` | 17 s, WAL | TLS handshake times out at 15 s, as in the shutdown, scale and converge reports | yes |
| `stopped-server` | 17 s SIGSTOP, no slow sync | The same TLS error | no |
| `marker-short` | 4 s, sandbox marker | Startup recovers | n/a |
| `marker-timeout` | 12 s, sandbox marker | `poll(&startup, 1, 10000)`, same log lines as the preflight report | yes |
| `start-stall` | 17 s, checkpoint after `B` | `timeout: first start`, same last line as the start report | yes |

[Results](evidence/amd64.json) are for the reviewed amd64 binary `44588bd9…d0f6f3`.

The [merged build](evidence/merged-amd64.json) passed all 13 cases. The
startup poll now names `policy.deadline` and retains the 10-second default.

For a separate diagnostic run, use the following command from this directory.
It records sync durations by process role on the selected filesystem during
the 60-second workload. It never arms the delay and cannot qualify acceptance.

```sh
python3 -B observe.py /absolute/path/bloodkube /tmp/observation.json --state-dir /var/tmp
```

The [unforced Btrfs observation](evidence/observed-amd64.json) verified 597
acknowledged writes. The server completed 1,499 sync calls, with one additional
call missing its end record during a run that included process kills. The
longest completed call took 5,383.856 ms. Steady API p99 reached 2,227.97 ms,
above both smoke and release limits. These maxima do not establish which
particular request waited on a sync. The diagnostic command reports workload
completion and leaves latency assessment to the reader.

## Limits

* This shows that a slow sync is sufficient for each failure. The archived reports have no
  sync times, so it does not show that storage caused them. `stopped-server` gives
  the same TLS error without storage.
* Handshake failures need about 15 seconds of blocked syncs, and the preflight failure
  about 10. The longest sync measured in the review was 5.46 seconds, on another subvolume.
* Release runs omit the shim. Diagnostic timings include instrumentation overhead.
