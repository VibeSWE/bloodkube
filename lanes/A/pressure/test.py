"""Disk-full and unavailable-storage tests against the real A provider.

The append and rotation parts inject errno with an LD_PRELOAD shim. The
unavailable part uses file modes. The volume part must run in
a private mount namespace and uses genuine ENOSPC/EROFS from a small tmpfs.
Every recovery probe runs the stock binary without the shim.
"""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys

work = Path(sys.argv[1])
STOCK = work / "stock/provider"
SESSION = work / "session/provider"
part = sys.argv[2]
trace = work / f"trace-{part}"
CODES = [errno.ENOSPC, errno.EDQUOT, errno.EIO]


def cmd(op, rev=0, key="", value="", request=""):
    return dict(op=op, revision=rev, key=key, value=value, request=request)


def put(rev, value, request, key="k"):
    return cmd("put", rev, key, value, request)


LIST, WATCH = cmd("list"), cmd("watch")


def launch(db, *commands, binary=STOCK, faults=None, stdout=subprocess.PIPE):
    env = {k: v for k, v in os.environ.items() if k not in ("LD_PRELOAD", "BK_FAULT", "BK_TRACE")}
    if faults is not None:
        trace.unlink(missing_ok=True)
        env.update(LD_PRELOAD=str(work / "fault.so"), BK_FAULT=faults, BK_TRACE=str(trace))
    return subprocess.run([binary, db], input=json.dumps(commands), text=True, env=env,
                          stdout=stdout, stderr=subprocess.PIPE, timeout=60)


def good(db, *commands):
    p = launch(db, *commands)
    assert p.returncode == 0, p
    out = [json.loads(x) for x in p.stdout.splitlines()]
    assert len(out) == len(commands), p
    return out


def bad(db, *commands, acks=0, faults=None):
    """A failed run exits by itself, having acknowledged exactly acks commands."""
    p = launch(db, *commands, faults=faults)
    assert p.returncode > 0, (faults, p)
    out = [json.loads(x) for x in p.stdout.splitlines()]
    assert [r["outcome"]["code"] for r in out] == ["ok"] * acks, (faults, p)
    if faults:
        assert "injected" in trace.read_text(), faults
    return out


def code(reply):
    return reply["outcome"]["code"]


def fresh(name, *commands):
    db = work / name
    db.mkdir()
    if commands:
        assert all(code(r) == "ok" for r in good(db, *commands))
    return db, db / "store.wal"


def near_full(db):
    """Real writes up to, but not across, the 16 MiB rotation threshold."""
    ops = [put(i, str(i).zfill(65000), f"r{i}") for i in range(258)]
    for at in range(0, 257, 15):
        good(db, *ops[at:min(at + 15, 257)])
    return ops


def append():
    a, b, c = put(0, "one", "a"), put(1, "two" * 400, "b"), put(2, "three", "c")
    db, wal = fresh("append", put(0, "seed", "seed", "other"))
    base = wal.read_bytes()
    a["revision"], b["revision"], c["revision"] = 0, 2, 3
    view = (LIST, WATCH)
    good(db, a)
    after_a, seen_a = wal.read_bytes(), good(db, *view)
    wal.write_bytes(base)
    # One session owns one term, so the control must use the same batch.
    good(db, a, b)
    after_b, seen_b = wal.read_bytes(), good(db, *view)
    assert after_b.startswith(after_a)

    # Fail the second of three mutations. Recovery issues the first WAL fsync.
    cases = 0
    for err in CODES:
        for rule, tail in [(f"write:store.wal:2:{err}", 0),
                           (f"write:store.wal:2:{err}:half", (len(after_b) - len(after_a)) // 2),
                           (f"fsync:store.wal:3:{err}", len(after_b) - len(after_a))]:
            wal.write_bytes(base)
            bad(db, a, b, c, acks=1, faults=rule)
            assert wal.read_bytes() == after_b[:len(after_a) + tail], rule
            whole = len(after_a) + tail == len(after_b)
            assert good(db, *view) == (seen_b if whole else seen_a), rule
            assert wal.read_bytes() == (after_b if whole else after_a), rule
            retry = good(db, a, b, c)
            assert [code(r) for r in retry] == ["duplicate", "duplicate" if whole else "ok", "ok"]
            assert good(db, LIST)[0]["cursor"] == 4
            cases += 1
    print(f"append: {cases} write/short-write/fsync errors, one prior ack, no false ack, retry passed")

    # Nothing may be served while the store cannot be opened, read, or fenced.
    torn = after_b[:-1]
    for err in CODES:
        for rule, image in [(f"open:store.wal:1:{err}", after_b), (f"fsync:dir:1:{err}", after_b),
                            (f"read:store.wal:1:{err}", after_b), (f"read:store.wal:2:{err}", after_b),
                            (f"read:store.wal:3:{err}", after_b), (f"fsync:store.wal:1:{err}", after_b),
                            (f"trim:store.wal:1:{err}", torn), (f"fsync:store.wal:1:{err}", torn)]:
            wal.write_bytes(image)
            bad(db, LIST, a, c, faults=rule)
            left = wal.read_bytes()
            assert left == image or (image == torn and left == after_a), rule
            assert good(db, *view) == (seen_a if image == torn else seen_b), rule
    print("recovery: 24 open/read/trim/fsync errors served nothing and then reopened")

    # A surviving process must stay fenced even if the device heals at once.
    later = [LIST, WATCH, cmd("epoch"), a, c, b]
    for err in CODES:
        for rule in [f"write:store.wal:2:{err}", f"write:store.wal:2:{err}:half",
                     f"fsync:store.wal:3:{err}"]:
            wal.write_bytes(base)
            p = launch(db, a, b, *later, binary=SESSION, faults=rule)
            out = [json.loads(x) for x in p.stdout.splitlines()]
            assert p.returncode == 0 and code(out[0]) == "ok", p
            assert out[1:] == ["fault"] * (1 + len(later)), (rule, out)
            lines = trace.read_text().splitlines()
            assert lines[-1].endswith("injected"), (rule, lines)  # no store I/O after the fault
            assert code(good(db, b)[0]) == ("duplicate" if "fsync" in rule else "ok")
    print("poison: 9 transient errors fenced every later read and write until reopen")

    # The reply device can fill independently of the store.
    wal.write_bytes(base)
    with open("/dev/full", "w") as full:
        p = launch(db, a, b, stdout=full)
    assert p.returncode > 0 and wal.read_bytes() == after_a
    assert [code(r) for r in good(db, a, b)] == ["duplicate", "ok"]
    print("reply ENOSPC: committed without acknowledgement, retry was duplicate")

    # A subsequent fsync alone cannot repair a failed writeback.
    for err in CODES:
        wal.write_bytes(after_a)
        bad(db, b, faults=f"fsync:store.wal:2:{err}")
        uncertain = wal.read_bytes()  # b was proposed in a new leader term
        assert uncertain.startswith(after_a) and len(uncertain) > len(after_a)
        for rule in ["rewrite:store.wal:1", "rewrite:store.wal:1", "fsync:store.wal:1"]:
            bad(db, b, LIST, faults=f"{rule}:{err}")
            assert wal.read_bytes() == uncertain
        bad(db, b, LIST, faults=f"rewrite:store.wal:1:{err}:half")
        assert wal.read_bytes() == uncertain
        p = launch(db, b, faults="")
        assert p.returncode == 0 and code(json.loads(p.stdout)) == "duplicate"
        calls = trace.read_text().splitlines()
        assert calls[-2:] == ["rewrite store.wal ok", "fsync store.wal ok"], calls
        assert not any(x.startswith(("write", "trim")) for x in calls), calls
        assert wal.read_bytes() == uncertain
    print("retry: 3 failed syncs, 12 failed recoveries, exact rewrite and sync before duplicate")


def rotation():
    db, wal = fresh("rotation")
    ops = near_full(db)
    trigger, following = ops[257], put(258, "next", "next")
    full, before = wal.read_bytes(), good(db, LIST, WATCH, cmd("watch", 250))
    good(db, trigger)
    rotated, after = wal.read_bytes(), good(db, LIST, WATCH, cmd("watch", 250))
    assert rotated[:8] == b"BKAPACK2"
    base = 24 + int.from_bytes(rotated[8:16], "little")
    nxt = db / "store.wal.next"
    E, count = errno.ENOSPC, 0
    for err in CODES:
        for rule, image in [
                (f"open:store.wal.next:1:{err}", full), (f"write:store.wal.next:1:{err}", full),
                (f"write:store.wal.next:1:{err}:half", full), (f"fsync:store.wal.next:1:{err}", full),
                (f"rename:store.wal.next:1:{err}", full),
                # Cleanup is unavailable too, leaving a stale temporary file.
                (f"write:store.wal.next:1:{err}:half,unlink:store.wal.next:2:{err}", full),
                (f"fsync:dir:2:{err}", rotated[:base]), (f"write:store.wal:1:{err}", rotated[:base]),
                (f"write:store.wal:1:{err}:half", None), (f"fsync:store.wal:2:{err}", rotated)]:
            wal.write_bytes(full)
            bad(db, trigger, following, faults=rule)
            if image is None:
                left = wal.read_bytes()
                assert rotated.startswith(left) and base < len(left) < len(rotated), rule
            else:
                assert wal.read_bytes() == image, rule
            assert nxt.exists() == ("unlink" in rule), rule
            if rule.startswith("fsync:dir:"):
                for _ in range(2):
                    bad(db, LIST, trigger, faults=f"fsync:dir:1:{err}")
                    assert wal.read_bytes() == image
            done = image == rotated
            assert good(db, LIST, WATCH, cmd("watch", 250)) == (after if done else before), rule
            assert code(good(db, trigger)[0]) == ("duplicate" if done else "ok"), rule
            assert wal.read_bytes() == rotated and not nxt.exists(), rule
            count += 1
    wal.write_bytes(full)
    for _ in range(3):
        bad(db, trigger, faults=f"write:store.wal.next:1+:{E}:half")
        assert wal.read_bytes() == full and not nxt.exists()
    print(f"rotation: {count} errors plus 3 repeated failures kept a complete image, retry passed")


def unavailable():
    assert os.geteuid() != 0, "permission cases need an ordinary user"
    missing = work / "absent"
    bad(missing, put(0, "x", "x"))
    assert not missing.exists()
    db, wal = fresh("denied", put(0, "x", "x"))
    image, seen = wal.read_bytes(), good(db, LIST)
    for path, mode, restore in [(wal, 0o400, 0o600), (wal, 0, 0o600), (db, 0, 0o700)]:
        path.chmod(mode)
        try:
            bad(db, LIST, put(1, "y", "y"))
        finally:
            path.chmod(restore)
        assert wal.read_bytes() == image and good(db, LIST) == seen
    wal.rename(db / "away")
    db.chmod(0o500)  # protected empty mountpoint: must not start a new store
    try:
        bad(db, LIST, put(0, "x", "x"))
        assert not wal.exists()
    finally:
        db.chmod(0o700)
    wal.symlink_to(db / "away")
    bad(db, LIST)
    wal.unlink()
    (db / "away").rename(wal)
    assert good(db, LIST) == seen and code(good(db, put(1, "y", "y"))[0]) == "ok"
    print("unavailable: missing, denied, read-only, unpopulated and symlinked stores failed closed")


def sustained(db, wal, free, fill):
    """One store across five real rotations, full disks, retries and an epoch change."""
    import time
    begin = time.monotonic()
    high = commits = rev = rotations = failures = 0
    first = last = None
    sizes = []
    for batch in range(100):
        # Compact each batch so checkpoint growth reflects the retry window,
        # not an ever-increasing history. Each invocation is a new process.
        ops = []
        for j in range(15):
            q = put(rev + j, str(rev + j + 1).zfill(65000), f"put-{rev+j}")
            ops.append(q)
        ops.append(cmd("compact", rev + 15, request=f"floor-{rev+15}"))
        for j, q in enumerate(ops):
            epoch = (commits + j) // 1024
            if epoch:
                q["op"] += f"@{epoch}"

        inode = wal.stat().st_ino if last else None
        if rotations > failures // 3 and (-wal.stat().st_size) % os.sysconf("SC_PAGE_SIZE") < 65000:
            # Churn while completely full. Nothing after the failed proposal
            # may escape and recovery must reclaim exactly the torn suffix.
            image = wal.read_bytes()
            room = free()
            fill(0)
            for _ in range(3):
                bad(db, *ops[:2])
                dup, snap = good(db, last, LIST)
                assert code(dup) == "duplicate" and snap["cursor"] == rev
                assert snap["events"][0]["value"] == last["value"]
                assert wal.read_bytes() == image and free() == 0
                failures += 1
            (db.parent / "ballast").unlink()
            assert free() == room

        replies = good(db, *ops)
        assert all(code(r) == "ok" for r in replies)
        assert [r["cursor"] for r in replies] == [*range(rev+1, rev+16), rev+15]
        commits += len(ops)
        rev += 15
        first = first or ops[0]
        last = ops[-2]
        high = max(high, wal.stat().st_size)
        if inode is not None and inode != wal.stat().st_ino:
            rotations += 1
            with wal.open("rb") as stream:
                assert stream.read(8) == b"BKAPACK2"
            sizes.append(wal.stat().st_size)
            assert not (db / "store.wal.next").exists()
        if rotations == 5 and failures == 15:
            break
    assert rotations == 5 and failures == 15 and commits > 1024
    old, recent, snap, watch = good(db, first, last, LIST, cmd("watch", rev - 1))
    assert [code(old), code(recent), code(watch)] == ["stale", "duplicate", "expired"]
    assert snap["cursor"] == rev and len(snap["events"]) == 1
    assert snap["events"][0]["value"] == last["value"]
    assert high < 20 << 20 and max(sizes) < 4 << 20, (high, sizes)
    print(f"PASS sustained rotations={rotations} full_retries={failures} commits={commits} "
          f"revision={rev} peak_batch_bytes={high} post_rotation_bytes={sizes} "
          f"seconds={time.monotonic()-begin:.3f}")


def volume():
    mount = work / "volume"
    mount.mkdir()

    def sh(*args):
        subprocess.run(args, check=True)

    def free():
        s = os.statvfs(mount)
        return s.f_bavail * s.f_frsize

    def fill(leave):
        """Consume the private tmpfs, never the host, except for leave bytes."""
        assert os.path.ismount(mount) and os.statvfs(mount).f_blocks * page <= 24 << 20
        with open(mount / "ballast", "wb") as f:
            f.write(b"\0" * (free() - leave))
        assert free() == leave, free()

    page = os.sysconf("SC_PAGE_SIZE")
    assert page in (4096, 16384, 65536)
    sh("mount", "-t", "tmpfs", "-o", "size=1m,nr_inodes=8,mode=700", "bk-pressure", str(mount))
    db = mount / "db"
    db.mkdir()
    wal = db / "store.wal"
    a, b = put(0, "a" * (page - 1024), "a"), put(1, "z" * 60000, "b")
    small = put(1, "s" * 5000, "s")
    tiny = put(1, "t", "t")

    # A full volume at first boot may create an empty file but no history.
    fill(0)
    bad(db, a)
    assert wal.stat().st_size == 0 and good(db, LIST)[0]["cursor"] == 0
    (mount / "ballast").unlink()
    good(db, a)
    image, seen = wal.read_bytes(), good(db, LIST, WATCH)

    # Leave under one page of space within the seed. A proposal can
    # never exceed 64 KiB including its header, even on 64 KiB ARM.
    assert page - 1024 < len(image) < page - 256
    for leave, op in [(0, b), (page if page < 60000 else 0, b),
                      (32768 if page <= 32768 else 0, b), (0, small)]:
        fill(leave)
        for _ in range(3):
            bad(db, op, tiny)
            torn = wal.stat().st_size
            # The kernel accepted a genuine short write into the last pages.
            assert torn == page + leave, (leave, torn)
            assert good(db, LIST, WATCH) == seen and wal.read_bytes() == image
            assert free() == leave  # recovery returned the torn pages
            assert code(good(db, a)[0]) == "duplicate"
        (mount / "ballast").unlink()
        assert code(good(db, op)[0]) == "ok" and code(good(db, op)[0]) == "duplicate"
        assert good(db, LIST)[0]["events"][0]["value"] == op["value"]
        wal.write_bytes(image)
    # A batch acknowledges only what fit before the volume filled.
    fill(0)
    bad(db, tiny, put(2, "z" * 60000, "late"), put(2, "no", "no"), acks=1)
    assert good(db, LIST)[0]["cursor"] == 2 and code(good(db, tiny)[0]) == "duplicate"
    print("tmpfs: 13 genuine ENOSPC appends, full-volume reads and retry after space returned")

    # Remounting read-only is a real unavailable device for this provider.
    image, seen = wal.read_bytes(), good(db, LIST)
    sh("mount", "--options-mode", "ignore", "-o", "remount,ro", str(mount))
    bad(db, LIST, put(2, "ro", "ro"))
    assert wal.read_bytes() == image
    sh("mount", "--options-mode", "ignore", "-o", "remount,rw", str(mount))
    assert good(db, LIST) == seen
    (mount / "ballast").unlink()
    assert code(good(db, put(2, "ro", "ro"))[0]) == "ok"

    # Inode exhaustion fails creation of a new WAL, before any reply.
    other = mount / "other"
    other.mkdir()
    spare = []
    try:
        while True:
            path = mount / f"inode{len(spare)}"
            path.touch()
            spare.append(path)
    except OSError as e:
        assert e.errno == errno.ENOSPC
    bad(other, a)
    assert not (other / "store.wal").exists()
    for path in spare:
        path.unlink()
    assert code(good(other, a)[0]) == "ok"
    print("tmpfs: EROFS remount and inode exhaustion failed closed and recovered")
    sh("umount", str(mount))

    # The WAL fits, but its replacement does not.
    sh("mount", "-t", "tmpfs", "-o", "size=18m,mode=700", "bk-pressure", str(mount))
    db.mkdir()
    ops = near_full(db)
    image, seen = wal.read_bytes(), good(db, LIST, cmd("watch", 250))
    room = free()
    for _ in range(3):
        bad(db, ops[257], tiny)
        assert wal.read_bytes() == image and free() == room
        assert [p.name for p in db.iterdir()] == ["store.wal"]
        assert good(db, LIST, cmd("watch", 250)) == seen
    sh("mount", "--options-mode", "ignore", "-o", "remount,size=32m", str(mount))
    assert code(good(db, ops[257])[0]) == "ok" and wal.stat().st_size < len(image) // 2
    assert code(good(db, ops[257])[0]) == "duplicate" and good(db, LIST)[0]["cursor"] == 258
    wal.unlink()
    sh("mount", "--options-mode", "ignore", "-o", "remount,size=24m", str(mount))
    sustained(db, wal, free, fill)
    sh("umount", str(mount))
    print("tmpfs: 3 genuine ENOSPC rotations kept the old WAL, rotation passed after growth")


PARTS = dict(append=append, rotation=rotation, unavailable=unavailable, volume=volume)
PARTS[part]()
