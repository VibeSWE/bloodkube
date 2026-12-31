"""Local fixture driver. All store operations and recovery run in Blood."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

stage = Path(sys.argv[1])
db = stage / "data"
db.mkdir()
wal = db / "store.wal"
provider = stage / "provider"


# Bad invocation or input must not create a WAL or start recovery.
for args, payload in [([], "[]"), ([db, db], "[]"), ([db], "[")]:
    bad = subprocess.run([provider, *args], input=payload, text=True, capture_output=True, timeout=5)
    assert bad.returncode > 0 and not bad.stdout and not wal.exists(), bad


def run(*commands, fail=False, cut=None):
    p = subprocess.run([provider, db], input=json.dumps(commands), text=True,
                       capture_output=True, timeout=10,
                       env=dict(os.environ, LANE_CUT=cut or ""))
    if cut and cut != "sync-error":
        assert p.returncode == -signal.SIGKILL, (cut, p)
    elif fail:
        assert p.returncode != 0 and not p.stdout, p
    else:
        assert p.returncode == 0, p
    return [json.loads(line) for line in p.stdout.splitlines()]


def cmd(op, rev=0, key="", value="", request=""):
    return dict(op=op, revision=rev, key=key, value=value, request=request)


def watch(rev):
    return cmd("watch", rev)


listing = cmd("list")
pack = Path("investigations/s3")
queries = json.loads((pack / "inputs/store.json").read_text())
golden = json.loads((pack / "golden/store.json").read_text())
answers = [run(q)[0]["outcome"] for q in queries]
assert dict(version=0, results=answers) == golden
assert run(watch(2))[0]["events"] == []
print("S3 v0 store: 7/7 exact across process restarts", flush=True)

# Synthetic fixture. Preserve actual acknowledged prefixes, then inject
# every possible strictly partial final frame, including a compact marker.
wal.unlink()
ops = [queries[0], queries[4], queries[5], cmd("delete", 2, "ns/p", "", "del"),
       cmd("put", 0, "ns/p", "三", "new")]
prefixes = [b""]
states = [run(listing, watch(0), watch(2))]
for op in ops:
    assert run(op)[0]["outcome"]["code"] == "ok"
    prefixes.append(wal.read_bytes())
    states.append(run(listing, watch(0), watch(2)))
assert states[-1][0]["cursor"] == 4
assert [e["deleted"] for e in states[-1][2]["events"]] == [True, False]
cuts = 0
for i, op in enumerate(ops):
    for stop in range(len(prefixes[i]), len(prefixes[i+1])):
        wal.write_bytes(prefixes[i+1][:stop])
        assert run(listing, watch(0), watch(2)) == states[i], (i, stop)
        assert wal.read_bytes() == prefixes[i]
        assert run(op)[0]["outcome"]["code"] == "ok"
        assert wal.read_bytes() == prefixes[i+1]
        cuts += 1
print(f"torn WAL: {cuts} byte cuts over {len(ops)} entries, repair + retry", flush=True)

for offset in [0, 8, 12, 16, -1]:
    data = bytearray(prefixes[-1])
    data[offset] ^= 1
    wal.write_bytes(data)
    run(listing, fail=True)
    assert wal.read_bytes() == data
# Valid CRCs, invalid log order. Never discard an acknowledged suffix.
wal.write_bytes(prefixes[2] + prefixes[1])
run(listing, fail=True)
assert wal.read_bytes() == prefixes[2] + prefixes[1]
wal.write_bytes(prefixes[1])
with wal.open("rb") as held:
    fcntl.flock(held, fcntl.LOCK_EX)
    run(listing, fail=True)
run(cmd("put", 1, "ns/p", "x"*65536, "huge"), fail=True)
assert run(dict(ops[0], value="different"))[0]["outcome"]["code"] == "invalid"
assert wal.read_bytes() == prefixes[1]
# Synthetic capacity fixture. Even a valid proposal must fit the log.
wal.unlink()
large = [cmd("put", i, "big", "v" * 65000, str(i)) for i in range(257)]
for start in range(0, 257, 15):
    run(*large[start:start+15])
size = wal.stat().st_size
run(cmd("put", 257, "big", "v" * 65000, "full"), fail=True)
assert wal.stat().st_size == size <= 16777216
assert run(listing)[0]["cursor"] == 257
print("corruption, writer exclusion, size limit and request mismatch passed", flush=True)

wal.unlink()
writes = [cmd("put", i, "k", str(i+1), str(i+1)) for i in range(70)]
assert [r["cursor"] for r in run(*writes)] == list(range(1, 71))
expired, snap, bad = run(watch(5), listing, watch(71))
assert expired["outcome"]["retry"] == "relist" and snap["cursor"] == 70
assert bad["outcome"]["code"] == "invalid"
cursor = 6
while cursor < 70:
    page = run(watch(cursor))[0]
    assert [e["revision"] for e in page["events"]] == list(range(cursor+1, cursor+9))
    assert page["cursor"] == cursor + 8
    cursor = page["cursor"]
assert run(writes[0])[0]["outcome"]["value"] == "1"
second = cmd("put", 0, "other", "value", "other")
update = cmd("put", 70, "k", "updated", "update")
run(second, update)
assert [e["revision"] for e in run(watch(snap["cursor"]))[0]["events"]] == [71, 72]
assert sorted(e["revision"] for e in run(listing)[0]["events"]) == [71, 72]
print("64-event retention, 8-page replay, multi-key CAS and relist passed", flush=True)

# Instrument only the temporary test build. Each cut terminates the actual
# writer without unwinding. The normal binary handles every subsequent read.
def inject(file, old, new):
    path = stage / file
    source = path.read_text()
    assert source.count(old) == 1
    path.write_text(source.replace(old, new))


inject("wal.blood", "extern service Disk {", '''extern service Disk {
    fn cut(name: [u8]) = "bk_a_cut"''')
inject("store.blood", "    s.poisoned = false", '''    Disk.cut("synced")
    s.poisoned = false''')
inject("driver.blood", "        std.sys.Stdio.write_out", '''        Disk.cut("applied")
        std.sys.Stdio.write_out''')
inject("driver.blood", 'n")?', 'n")?\n        Disk.cut("ack")')
inject("io.c", "int bk_a_write", '''
#include <stdlib.h>
#include <signal.h>
static int pending;
static int at(const char *name) { return !strcmp(getenv("LANE_CUT"), name); }
void bk_a_cut(const char *name, size_t n) {
    const char *cut = getenv("LANE_CUT");
    if (strlen(cut) == n && !memcmp(name, cut, n)) kill(getpid(), SIGKILL);
}
int bk_a_write''')
inject("io.c", "    return write", '''
    pending = 1;
    bk_a_cut("before", 6);
    if (at("partial")) {
        if (write(fd, p, n/2) != (ssize_t)(n/2)) abort();
        kill(getpid(), SIGKILL);
    }
    return write''')
inject("io.c", "return fsync(fd);", '''
    if (pending) {
        bk_a_cut("written", 7);
        if (at("sync-error")) return -1;
    }
    return fsync(fd);''')
subprocess.run(["blood", "build", "--offline", "--opt", "1", "-o", "faults"], cwd=stage, check=True)
for i, op in enumerate(ops):
    for cut in ["before", "partial", "written", "sync-error", "synced", "applied", "ack"]:
        wal.write_bytes(prefixes[i])
        provider = stage / "faults"
        out = run(op, cut=cut, fail=True)
        assert len(out) == int(cut == "ack")
        if out:
            assert out[0]["outcome"]["code"] == "ok"
        provider = stage / "provider"
        complete = cut not in ("before", "partial")
        assert run(listing, watch(0), watch(2)) == states[i + complete], (i, cut)
        retry = run(op)[0]["outcome"]["code"]
        assert retry == ("duplicate" if complete else "ok")
        assert wal.read_bytes() == prefixes[i+1]
print("30 SIGKILL restarts + 5 injected sync errors: all prefixes and retries passed")
