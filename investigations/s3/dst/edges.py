"""Sweep power cuts over every disk edge of the S3 journal and check the bytes independently."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess
import sys
import zlib

POWERS, PLANTS, SCENARIOS = 16, 7, 4
# Frozen on purpose. A changed write or sync in the journal has to be reviewed here.
CREATE = ["open /.wal.lock", "open /.wal.blood-tmp-0-0", "write /.wal.blood-tmp-0-0",
          "sync /.wal.blood-tmp-0-0", "rename /.wal.blood-tmp-0-0 /wal", "sync /"]
COMMIT = ["open /.wal.lock", "sync /wal", "sync /", "open /wal", "write /wal", "sync /wal"]
PLANS = [CREATE + COMMIT * 4] + [COMMIT[:1] + ["truncate /wal"] + COMMIT[1:]] * 3
PUT = {"op": "put", "key": "counter"}
STEPS = [dict(PUT, request="A", revision=0, value="1"),
         dict(PUT, request="B", revision=1, value="2π"),
         {"op": "compact", "key": "counter", "request": "K", "revision": 1, "value": ""},
         dict(PUT, request="C", revision=2, value="3")]


def run(binary, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("S3_EDGE_")}
    proc = subprocess.run([binary], env=clean | env, stdout=subprocess.PIPE, text=True, timeout=120)
    return proc.returncode, proc.stdout


def parse(text):
    """Return the stored steps, creation included, and the torn tail."""
    data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if not data:
        return [], b""
    header, *lines, tail = data.split(b"\n")
    assert json.loads(header) == {"format": 0, "generation": "s3-edge", "key": "counter"}
    steps = ["create"]
    for line in lines:
        crc, body = line.split(b" ", 1)
        assert int(crc) == zlib.crc32(body), "checksum"
        steps.append(json.loads(body))
    return steps, tail


def check(e):
    _, scenario, at, side, stop, _ = e["draws"]
    assert not e["error"], e["error"]
    assert e["plan"] == PLANS[scenario], "edge plan changed"
    assert e["cut"] == (e["plan"][at-1] if at else ""), "cut label"
    want = ["create"] + STEPS[:4 if scenario == 0 else 2]
    before, tail = parse(e["before"])
    recovered, rest = parse(e["recovered"])
    final, end = parse(e["final"])
    acked, kept = e["acked"], len(before)
    assert e["committed"] == kept, "recovered count"
    assert not rest and not end, "fragment left"
    assert recovered == before == want[:kept], "lost, phantom or reordered step"
    assert acked <= kept <= acked + 1, "acknowledged step lost or unknown step kept"
    assert (acked < len(want)) == bool(at), "unacknowledged step"
    again = bool(at) and kept > acked
    step = want[acked] if at else None
    if again and step != "create" and step["op"] == "compact":
        want = want[:kept] + want[acked:]  # v0 has no receipt for a compaction
        reply = "repeated"
    elif step == "create":
        reply = "exists" if again else "created"
    else:
        reply = ("duplicate" if again else "ok") if at else ""
    assert final == want and e["reply"] == reply, "retry"
    puts = [s["request"] for s in final[1:] if s["op"] == "put"]
    assert len(puts) == len(set(puts)), "duplicate put"
    outcome = "missing" if not kept else "torn" if tail else "new" if again else "old"
    assert e["outcome"] == outcome, "outcome"
    # What one side of an edge can leave behind, apart from any random draw.
    if at and acked and want[acked] != "create":
        commit = e["plan"][at-1:at+1]
        last = e["cut"] == "sync /wal" and commit[1:] != ["sync /"]
        if last and side:
            assert outcome == "new", "stable sync did not keep the record"
        if e["cut"] == "write /wal" and not side:
            assert outcome == "old", "a record came before its write"
        if stop and ((e["cut"] == "write /wal" and side) or (last and not side)):
            assert outcome == "new", "a stopped process lost written bytes"
    return outcome


def main(binary):
    if not __debug__:
        raise RuntimeError("requires enabled assertions")
    shards = [(p, s) for p in range(PLANTS) for s in range(SCENARIOS)]
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        outputs = list(pool.map(lambda x: run(binary, S3_EDGE_SHARD="%d %d" % x), shards))
        digest, replays, total = hashlib.sha256(), [], 0
        for (plant, scenario), (status, text) in zip(shards, outputs):
            lines = text.splitlines()
            rows = [json.loads(line) for line in lines]
            digest.update(text.encode())
            if plant:
                assert rows and status == int(any(e["error"] for e in rows)), (plant, scenario, status)
                assert all(e["error"] != "a second run differs" for e in rows), (plant, scenario)
                continue
            seen = {}
            for line, e in zip(lines, rows):
                try:
                    outcome = check(e)
                except Exception as why:
                    sys.exit(f"FAIL: {why!r}\n{line}\nreproduce: S3_EDGE_REPLAY={e['token']} {binary}")
                seen.setdefault((e["cut"], *e["draws"][3:5]), set()).add(outcome)
            assert status == 0
            points = [(0, 0)] + [(k, b) for k in range(1, len(PLANS[scenario]) + 1) for b in (0, 1)]
            assert [e["draws"] for e in rows] == [[0, scenario, k, b, stop, power]
                for k, b in points for stop in (0, 1) for power in range(POWERS)], "coverage"
            # After a write, a power loss has to keep nothing, a part and everything.
            assert seen["write /wal", 1, 0] >= {"old", "torn", "new"}, "tear coverage"
            if scenario:
                assert "torn" in seen["truncate /wal", 0, 1] & seen["truncate /wal", 1, 0], "repair coverage"
            counts = {name: sum(e["outcome"] == name for e in rows) for name in ("old", "torn", "new", "missing")}
            # One power draw per edge, side and ending, in a process of its own.
            replays += [(0, lines[i + i // POWERS % POWERS]) for i in range(0, len(rows), POWERS)]
            total += len(rows)
            print(f"scenario {scenario}: edges={len(PLANS[scenario])} cases={len(rows)} "
                  + " ".join(f"{k}={v}" for k, v in counts.items()))
        for plant in range(1, PLANTS):
            bad = [line for (p, _), (_, text) in zip(shards, outputs) if p == plant
                   for line in text.splitlines() if json.loads(line)["error"]]
            assert bad, f"planted bug {plant} escaped"
            first = json.loads(bad[0])
            replays += [(1, bad[0])] * 2
            print(f"planted {plant}: caught={len(bad)} first={first['token']} {first['error']}")
        for (status, line), got in zip(replays, pool.map(
                lambda r: run(binary, S3_EDGE_REPLAY=json.loads(r[1])["token"]), replays)):
            assert got == (status, line + "\n"), json.loads(line)["token"]
    for bad in ("bt1_2_s4_0_1_700", "bt1_7_s3-edge_1_z6", "bt1_7_s3-edge_0_z5", "bt1_7_s3-edge_0_7_z5",
                "bt1_7_s3-edge_0_z2_31_z3", "bt1_7_s3-edge_0_z3_1_z2", "broken"):
        assert run(binary, S3_EDGE_REPLAY=bad) == (2, ""), bad
    controls = SCENARIOS * 2 * POWERS
    print(f"PASS: {total} cases ({total-controls} cuts, {controls} controls), {len(replays)} fresh replays identical, 7 invalid tokens rejected. "
          f"sha256={digest.hexdigest()}")


if __name__ == "__main__":
    main(*sys.argv[1:])
