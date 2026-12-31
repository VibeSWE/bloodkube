"""Disposable fixture. Run inside the runner's temporary package directory."""
import ctypes
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess

# Reap the private namespace init and monitor after killing their anchor.
assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
signal.alarm(30)
slot = Path("recovery")
slot.mkdir()
events = json.loads(Path("input.json").read_text())
events.append(dict(op="assign", uid="u2", attempt=1, node="n1", revision=4))
(slot / "input.json").write_text(json.dumps(events))
checkpoint = slot / "checkpoint"
journal = slot / "journal"


def run(*args, success=True):
    result = subprocess.run(["../worker", *args], cwd=slot, capture_output=True,
                            text=True, timeout=12)
    assert (result.returncode == 0) == success, result
    return result


anchor = subprocess.Popen(["../worker"], cwd=slot, stderr=subprocess.PIPE, text=True)


def expect(fragment):
    for line in anchor.stderr:
        if fragment in line:
            print(line.strip())
            return line
    raise AssertionError(fragment)


try:
    ready = expect("ready=1")
    anchor.send_signal(signal.SIGSTOP)
    expect("samples=3")
    # Keep the anchor stopped while the independent monitor probes.
    projection = slot / "root/etc/resolv.conf"
    hidden = slot / "hidden"
    projection.rename(hidden)
    assert expect("ready=0") == ready.replace("ready=1", "ready=0")
    hidden.rename(projection)
    assert expect("ready=1") == ready
    assert run("resume", "u1/1@2").stdout == "stale"
    assert "flock" in run(success=False).stderr
    saved = json.loads(checkpoint.read_text())
    assert saved["logs"] == "A" and saved["generation"] == 1
    marker = slot / "claim/marker"
    inode = marker.stat().st_ino
finally:
    anchor.kill()
    assert anchor.wait() == -signal.SIGKILL
    while True:
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            break

journal.write_text('{"torn":')
(slot / "pending").write_text("interrupted write")
run()
assert marker.stat().st_ino == inode and marker.read_bytes() == b"u1"
assert json.loads((slot / "exit-1").read_text()) == dict(saved, status=-2)
assert json.loads(checkpoint.read_text())["generation"] == 4
assert run("logs", "u2/1").stdout == "ABC"
print("anchor death recovered, interrupted generation archived, marker inode retained")

# Simulate death after committing a terminal checkpoint before archiving it.
last = slot / "exit-4"
last.unlink()
journal.write_text("torn")
assert run().stderr == ""
assert last.read_bytes() == checkpoint.read_bytes() == journal.read_bytes()
journal.write_text("damaged reader view")
assert last.read_bytes() == checkpoint.read_bytes()
assert run().stdout == ""
assert last.read_bytes() == journal.read_bytes()
assert len(list(slot.glob("exit-*"))) == 4
print("terminal replay repaired journal and archive without launching")

# Simulate a recycled PID using the live test process. It must never be
# signalled or adopted. Repeated PIDs must yield separate archive entries.
for generation in (5, 6):
    stale = dict(saved, generation=generation, pid=os.getpid(), status=-2)
    (slot / f"exit-{generation}").write_text(json.dumps(stale, separators=(",", ":")))
stale["status"] = -1
checkpoint.write_text(json.dumps(stale, separators=(",", ":")))
run()
assert json.loads((slot / "exit-6").read_text())["pid"] == os.getpid()
assert json.loads(checkpoint.read_text())["generation"] == 9
print("simulated PID reuse preserved both histories and retried with fresh identity")

# A corrupt authoritative record must fail before collecting the old root.
root = slot / "root"
root.mkdir()
(root / "uid").write_text("keep")
for invalid in ("{", json.dumps(dict(saved, logs="ABC"), separators=(",", ":"))):
    checkpoint.write_text(invalid)
    run(success=False)
    assert (root / "uid").read_text() == "keep"
print("invalid checkpoint refused before collection")

# A legacy journal has no generation or authoritative checkpoint. Refuse
# to reuse the slot until the operator has migrated or retired its state.
checkpoint.unlink()
legacy = {k: saved[k] for k in ("active", "pid", "logs", "status")}
journal.write_text(json.dumps(legacy))
run(success=False)
assert json.loads(journal.read_text()) == legacy and not checkpoint.exists()
assert (root / "uid").read_text() == "keep"
print("legacy journal refused before collection")
