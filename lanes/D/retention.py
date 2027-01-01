"""Archive retention fixture. Run inside the runner's temporary package directory."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess

signal.alarm(60)
COUNT, BYTES = "BKD_HISTORY_MAX_COUNT", "BKD_HISTORY_MAX_BYTES"
base = {k: v for k, v in os.environ.items() if k not in (COUNT, BYTES)}
slot = Path("retention")
slot.mkdir()
events = json.loads(Path("input.json").read_text())
events.append(dict(op="assign", uid="u2", attempt=1, node="n1", revision=4))
(slot / "input.json").write_text(json.dumps(events))
checkpoint = slot / "checkpoint"


def run(count=None, size=None, success=True):
    env = dict(base)
    if count is not None:
        env[COUNT] = str(count)
    if size is not None:
        env[BYTES] = str(size)
    result = subprocess.run(["../worker"], cwd=slot, env=env, capture_output=True,
                            text=True, timeout=12)
    assert (result.returncode == 0) == success, result
    return result


def path(generation):
    return slot / f"exit-{generation}"


def encode(record):
    return json.dumps(record, separators=(",", ":"))


def seed(generation, logs="ABC"):
    path(generation).write_text(encode(dict(terminal, generation=generation, logs=logs)))


def generations():
    return sorted(int(p.name[5:]) for p in slot.glob("exit-*"))


def snapshot():
    return {p.name: (p.lstat().st_ino, p.lstat().st_mtime_ns, p.read_bytes())
            for p in slot.glob("exit-*")}


# Limits are validated before the slot changes, even on first use.
for name, value in ((COUNT, ""), (COUNT, "0"), (COUNT, "-1"), (COUNT, "+2"), (COUNT, " 2"),
                    (COUNT, "02"), (COUNT, "2x"), (COUNT, "4097"), (COUNT, str(2**64 + 2)),
                    (BYTES, "4095"), (BYTES, "16777217")):
    refused = run(**{"count" if name == COUNT else "size": value}, success=False)
    assert name in refused.stderr and refused.stdout == ""
    assert [p.name for p in slot.iterdir()] == ["input.json"]

# Rotation during live generations, by the count limit alone.
run(count=2)
assert generations() == [2, 3]
terminal = json.loads(checkpoint.read_text())
assert terminal["generation"] == 3 and terminal["status"] == 37
before = snapshot()
assert run(count=2).stdout == "" and snapshot() == before

# Interrupted recovery crosses 9 to 10, where a lexical sort would fail.
first = json.loads((slot / "input.json").read_text())[0]
checkpoint.write_text(encode(dict(terminal, generation=8, cursor=0, active=first,
                                  pid=0, logs="", status=-1)))
run(count=4)
assert generations() == [8, 9, 10, 11]
assert json.loads(path(8).read_text())["status"] == -2
run(count=3)
assert generations() == [9, 10, 11]
assert all(json.loads(path(g).read_text())["logs"] == "ABC" for g in generations())
print("count limit rotated live and interrupted generations in numeric order")

# The byte limit alone, at its exact boundary, with a terminal checkpoint.
for generation in generations():
    path(generation).unlink()
checkpoint.write_text(encode(dict(terminal, generation=50)))
for generation in range(40, 50):
    seed(generation, "x" * 1500)
run()
assert generations() == list(range(40, 51))  # Within both defaults.
exact = sum(path(g).stat().st_size for g in range(47, 51))
assert exact > 4096
run(size=exact)
assert generations() == [47, 48, 49, 50]
before = snapshot()
run(size=exact)
assert snapshot() == before
run(size=exact - 1)
assert generations() == [48, 49, 50]
# A small older record cannot jump over a larger one that did not fit.
seed(47, "x" * 3000)
seed(46)
run(size=4096)
assert generations() == [48, 49, 50]
print("byte limit kept the newest contiguous records and replay was idempotent")

# A missing terminal archive is rebuilt, then a partial sweep is finished.
path(50).unlink()
seed(12)
run(count=1)
assert generations() == [50] and path(50).read_bytes() == checkpoint.read_bytes()
before = snapshot()
run(count=1)
assert snapshot() == before
# Raising a limit cannot restore history.
run()
assert snapshot() == before

# Default limits, count first and then bytes.
for generation in range(10, 50):
    seed(generation)
run()
assert generations() == list(range(19, 51))
for generation in range(19, 50):
    seed(generation, "x" * 3500)
run()
kept = generations()
assert kept == list(range(kept[0], 51)) and 1 < len(kept) < 32
total = sum(path(g).stat().st_size for g in kept)
assert total <= 65536 < total + path(49).stat().st_size
print("default limits retained", len(kept), "large records in", total, "bytes")

# Nothing unrecognized is followed, counted or removed.
run(count=1)
victim = slot / "victim"
victim.write_text(encode(dict(terminal, generation=7)))
path(7).symlink_to("victim")
path(6).symlink_to("missing")
path(5).mkdir()
os.mkfifo(path(4))
path(3).write_text("operator notes")
path(2).write_text(encode(dict(terminal, generation=20)))
path(1).write_text(encode(dict(terminal, generation=1, logs="x" * 4096)))
for suffix in ("0", "09", "+9", "9.bak", "", str(2**64)):
    path(suffix).write_text(encode(dict(terminal, generation=9)))
seed(60)  # Newer than the checkpoint, so never silently discarded.
protected = {p.name for p in slot.iterdir()}
contents = victim.read_bytes()
seed(48)
seed(49)
run(count=2)
assert {p.name for p in slot.iterdir()} == protected | {"exit-49"}
run(count=1)
assert {p.name for p in slot.iterdir()} == protected
assert victim.read_bytes() == contents and path(7).is_symlink() and path(6).is_symlink()

# A symlink in place of the current archive fails closed and is preserved.
path(50).unlink()
victim.write_bytes(checkpoint.read_bytes())
path(50).symlink_to("victim")
run(count=1, success=False)
assert path(50).is_symlink() and victim.read_bytes() == checkpoint.read_bytes()
print("unknown entries, future generations and symlink targets were preserved")

# Blood refuses a package tree containing symlinks. Leave none for later steps.
shutil.rmtree(slot)
