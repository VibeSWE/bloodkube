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
                       capture_output=True, timeout=30,
                       env=dict(os.environ, LANE_CUT=cut or ""))
    if cut and not cut.endswith("-error"):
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
directory = os.open(db, os.O_DIRECTORY)
try:
    fcntl.flock(directory, fcntl.LOCK_EX)
    run(listing, fail=True)
finally:
    os.close(directory)
with wal.open("rb") as held:
    fcntl.flock(held, fcntl.LOCK_EX)
    run(listing, fail=True)
run(cmd("put", 1, "ns/p", "x"*65536, "huge"), fail=True)
assert run(dict(ops[0], value="different"))[0]["outcome"]["code"] == "invalid"
assert wal.read_bytes() == prefixes[1]
# Synthetic rotation fixture. Keep an old row, tombstone and explicit
# compaction floor alongside a hot key. Save a nearly full legacy WAL.
wal.write_bytes(prefixes[-1])
large = [cmd("put", 0 if i == 0 else i+4, "big", str(i).zfill(65000), str(i))
         for i in range(515)]
for start in range(0, 257, 15):
    run(*large[start:min(257, start+15)])
dead = cmd("put", 0, "gone", "old", "gone")
remove = cmd("delete", 262, "gone", "", "removed")
compact = cmd("compact", 260, request="floor")
run(dead, remove, compact)
full = wal.read_bytes()
assert len(full) <= 16777216 < len(full) + 65000
trigger = large[257]
before = run(listing, watch(259), watch(260), ops[0], remove, compact)
assert before[0]["cursor"] == 263
assert before[1]["outcome"]["retry"] == "relist"
assert before[2]["events"][-1]["deleted"]
assert all(r["outcome"]["code"] == "duplicate" for r in before[3:])
assert run(trigger)[0]["cursor"] == 264
rotated = wal.read_bytes()
assert len(rotated) < len(full) // 4
after = run(listing, watch(259), watch(260), ops[0], remove, compact)
assert after[0]["cursor"] == 264
assert after[2]["events"][:-1] == before[2]["events"]
assert [r["outcome"] for r in after[3:]] == [r["outcome"] for r in before[3:]]
assert run(dict(ops[0], value="different"))[0]["outcome"]["code"] == "invalid"
assert run(trigger)[0]["outcome"]["code"] == "duplicate"
assert run(dict(trigger, request="stale"))[0]["outcome"]["code"] == "conflict"
assert wal.read_bytes() == rotated

# A checkpoint must be whole. Only a partial trailing proposal is repairable.
base = 24 + int.from_bytes(rotated[8:16], "little")
for stop in [3, 7, 8, 15, 23, 24, base-1]:
    wal.write_bytes(rotated[:stop])
    run(listing, fail=True)
    assert wal.stat().st_size == stop
for at in [0, 8, 16, 20, 24, base-1]:
    damaged = bytearray(rotated)
    damaged[at] ^= 1
    wal.write_bytes(damaged)
    run(listing, fail=True)
    assert wal.read_bytes() == damaged
for stop in [base, base+1, base+15, base+16, len(rotated)-1]:
    wal.write_bytes(rotated[:stop])
    assert run(listing, watch(259), watch(260), ops[0], remove, compact) == before
    assert wal.read_bytes() == rotated[:base]
    assert run(trigger)[0]["cursor"] == 264
    assert wal.read_bytes() == rotated

# Cross the next threshold within a batch and keep using the replaced fd.
for i in range(258, 515):
    large[i]["revision"] = i+6
for start in range(258, 513, 15):
    run(*large[start:start+15])
tail = cmd("put", 521, "big", "continued", "tail")
assert [r["cursor"] for r in run(*large[513:], tail)] == [520, 521, 522]
assert wal.stat().st_size < 6000000
assert run(listing)[0]["cursor"] == 522
assert run(large[0])[0]["outcome"]["value"] == "5"
assert run(watch(458))[0]["events"][0]["revision"] == 459
assert run(watch(457))[0]["outcome"]["retry"] == "relist"
print(f"two rotations: {len(full)} -> {len(rotated)} bytes, final revision 522", flush=True)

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
for point, statement in [
        ("created", "    if (flock(next, LOCK_EX | LOCK_NB)) goto done;"),
        ("copied", "    if (write(next, data, n) != (ssize_t)n) goto done;"),
        ("stable", "    if (fsync(next)) goto done;"),
        ("renamed", '    if (renameat(dir, tmp, dir, "store.wal")) goto done;'),
        ("durable", "    if (fsync(dir)) goto done;"),
        ("swapped", "    if (dup3(next, fd, O_CLOEXEC) < 0) goto done;")]:
    inject("io.c", statement, f'    if (at("{point}-error")) goto done;\n'
           + statement + f'\n    bk_a_cut("{point}", {len(point)});')
inject("io.c", '    if (at("copied-error")) goto done;', '''
    if (at("copied-error") || at("half")) {
        if (write(next, data, n/2) != (ssize_t)(n/2)) abort();
        bk_a_cut("half", 4);
        goto done;
    }''')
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

# Synthetic crashes and syscall failures during publication and the first
# post-checkpoint append. Always reopen with the uninstrumented provider.
points = ["created", "copied", "stable", "renamed", "durable", "swapped"]
for cut in points + [p + "-error" for p in points] + [
        "half", "before", "partial", "written", "sync-error", "synced", "applied", "ack"]:
    wal.write_bytes(full)
    provider = stage / "faults"
    out = run(trigger, cut=cut, fail=True)
    assert len(out) == int(cut == "ack")
    provider = stage / "provider"
    complete = cut in ("written", "sync-error", "synced", "applied", "ack")
    observed = run(listing, watch(259), watch(260), ops[0], remove, compact)
    assert observed == (after if complete else before), cut
    assert run(trigger)[0]["outcome"]["code"] == ("duplicate" if complete else "ok")
    assert wal.read_bytes() == rotated, cut
print("rotation: 13 SIGKILL restarts and 7 errors passed")

# Synthetic receipt fixture. The old create would pass CAS again after delete.
wal.unlink()
create = cmd("put", 0, "reused", "old", "first")
delete = cmd("delete", 1, "reused", "", "second")
fills = [cmd("put", 0 if i == 2 else i, "counter", str(i), str(i))
         for i in range(2, 1023)]
boundary = cmd("compact", 1023, request="boundary")
epoch = cmd("epoch")
assert run(create, delete, *fills, epoch)[-1]["outcome"]["value"] == "0"
assert run(boundary, epoch)[-1]["outcome"]["value"] == "1"
assert run(create)[0]["outcome"]["code"] == "duplicate"
edge = wal.read_bytes()
fresh = cmd("put@1", 0, "new", "fresh", "first")
for cut in ["partial", "synced", "ack"]:
    wal.write_bytes(edge)
    provider = stage / "faults"
    run(fresh, cut=cut, fail=True)
    provider = stage / "provider"
    old, retry = run(create, fresh)
    assert old["outcome"]["code"] == ("duplicate" if cut == "partial" else "stale")
    assert retry["outcome"]["code"] == ("ok" if cut == "partial" else "duplicate")

unchanged = wal.read_bytes()
for q, code in [(create, "stale"), (delete, "duplicate"), (boundary, "duplicate"),
                (dict(fresh, value="wrong"), "invalid"), (dict(fresh, op="put@2"), "invalid"),
                (dict(fresh, op="put@01"), "invalid"), (dict(create, request="unused"), "stale")]:
    assert run(q)[0]["outcome"]["code"] == code
assert wal.read_bytes() == unchanged
assert {e["key"] for e in run(listing)[0]["events"]} == {"counter", "new"}

# Rotate with the receipt window already full. Check both ends of the FIFO
# through the checkpoint and suffix, then close a second epoch.
hot = [cmd("put@1", 0 if i == 0 else 1024+i, "hot", "z"*65000, f"hot{i}")
       for i in range(258)]
for start in range(0, len(hot), 15):
    run(*hot[start:start+15])
image = wal.read_bytes()
assert image[:8] == b"BKAPACK2"
checkpoint = json.loads(image[24:24+int.from_bytes(image[8:16], "little")])
assert len(checkpoint["receipts"]) == 1024
assert all(len(r["request"]) == 64 for r in checkpoint["receipts"])
assert len(json.dumps(checkpoint["receipts"])) < 220000
assert run(fills[256])[0]["outcome"]["code"] == "stale"
assert run(fills[257])[0]["outcome"]["code"] == "duplicate"
assert run(fresh)[0]["outcome"]["code"] == "duplicate"
rest = [cmd("put@1", i-1, "hot", "end", f"end{i}") for i in range(1283, 2048)]
assert run(*rest, epoch)[-1]["outcome"]["value"] == "2"
assert run(fresh)[0]["outcome"]["code"] == "duplicate"
assert run(cmd("delete@2", 1024, "new", request="first"))[0]["cursor"] == 2048
assert run(fresh)[0]["outcome"]["code"] == "stale"
assert run(cmd("compact@2", 2048, request="floor"))[0]["outcome"]["code"] == "ok"
assert run(watch(2047))[0]["outcome"]["retry"] == "relist"
print("receipt window: 1024 retained, two epoch transitions, rotation and 3 crash cuts passed")
