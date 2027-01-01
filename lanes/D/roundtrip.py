"""Run the frozen S2 layout through the general importer, with no S2 gates."""
import json
from pathlib import Path
import signal
import subprocess
import tarfile
import uuid

signal.alarm(30)
work = Path("roundtrip")
slot = work / "pod-s2"
slot.mkdir(parents=True)
layout = work / "layout"
with tarfile.open("image.tar") as image:
    image.extractall(layout, filter="data")
(work / "pods.json").write_text(json.dumps([
    dict(uid="s2", pids=24, memoryMiB=96, cpuMillis=500)
]))
(slot / "image.json").write_text(json.dumps(dict(
    layout=str(layout.resolve()), entrypoint=[], args=[], segmentBytes=4096, segments=4
)))


def logs(*args):
    return subprocess.run(["../../worker", *args], cwd=slot, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)


def assign(attempt, expected):
    event = dict(op="assign", uid="s2", attempt=attempt, revision=attempt, node="n1")
    print(json.dumps(event), file=manager.stdin, flush=True)
    reply = json.loads(manager.stdout.readline())
    assert reply["code"] == expected, reply


def start():
    return subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet",
                             "--unit=bkd-" + uuid.uuid4().hex, "-p", "Delegate=yes",
                             "../worker", "manage"], cwd=work, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)


manager = start()
try:
    for attempt in (1, 2):
        assign(attempt, "ok")
        # The unmodified assembly writes A and exits 99 on stdin EOF.
        output = logs("follow", f"s2/{attempt}")
        assert output.stdout == b"A\n" and not output.stderr
        assign(attempt, "duplicate")
        assert json.loads((slot / "journal").read_text())["status"] == 99
finally:
    manager.stdin.close()
    assert manager.wait(timeout=5) == 0
assert logs("logs", "s2/1", "1").stdout == b"A\n"
assert logs("logs", "s2/2", "1").stdout == b"stale"
assert logs("logs", "s2/1").stdout == b"stale"
assert not (slot / "root").exists()
manager = start()
try:
    assign(2, "duplicate")
finally:
    manager.stdin.close()
    assert manager.wait(timeout=5) == 0
assert json.loads((slot / "journal").read_text())["generation"] == 2
print("OCI S2 round trip, natural exit 99, generation replay and restart passed")
