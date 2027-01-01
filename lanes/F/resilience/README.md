# F · Supervisor limits

`start` exits 70 when a child fails or exceeds a limit. Two limits were shorter
than healthy work on a loaded host, so a slow step ended the whole node.

| Step | Was | Now | Reason |
| --- | --- | --- | --- |
| Child ready | 5 s | 18 s | The worker's probe resolves the Service name. glibc resends a lost DNS query after 5 seconds. The probe ends itself at 15 |
| Sandbox start | 8 s | 15 s | The anchor syncs its journal, image and volume first |
| Drain | 5 s | 15 s | The anchor syncs its exit record and archive. Killing it there interrupts the archive |
| One server command | sum of steps | 25 s | Steps share one deadline |
| Server waits for a command | 20 s | 45 s | Covers a worker restart already under way, then the command |

A command or restart followed by shutdown stays within `TimeoutStopSec=45`.
Limits use the monotonic clock.

Nothing is retried and no failure is forgiven. A child that exits is reported at
once through its closed pipe or socket. A hung child is killed at its limit, and
either one still ends the supervisor with 70. The crash budget is unchanged.
A hung child is therefore detected up to 13 seconds later than before, and the
API can be busy for up to the command limit while one is slow.

A `logs` or `inspect` query that timed out used to leave its late reply in the
socket. That ended an idle supervisor, or was read as the answer to the next
command. Late replies are now counted and discarded in order.

## Tests

```sh
python3 -B lanes/F/resilience/test_supervisor.py
```

Needs a C compiler and takes about 26 seconds. It compiles the real `host.c`
against fake children that are slow, failed or hung. Set `HOST_C` to test another
revision, and `CC` for another compiler.

It does not run a sandbox, DNS or a disk. The endurance fixture covers those.
The archived failures fit these limits, but their reports did not record which
step was slow.
