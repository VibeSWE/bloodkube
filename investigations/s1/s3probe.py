"""Exercise the frozen v0 streams across real process restarts in one private directory."""
import argparse
import json
import os
from pathlib import Path
import re
import select
import signal
import shutil
import subprocess
import tempfile

if not __debug__:
    raise RuntimeError("assertions required")
parser = argparse.ArgumentParser()
parser.add_argument("host", type=Path)
parser.add_argument("--manifest", required=True)
args = parser.parse_args()
host = args.host.resolve()
fixtures = Path(__file__).resolve().parent.parent / "s3"
lanes = ("resource", "auth", "attempt")
inputs = {lane: json.loads((fixtures / "inputs" / f"{lane}.json").read_text()) for lane in lanes}
packs = {lane: {"version": 0, "results": []} for lane in lanes}
env = {"HOME": "/absent", "PATH": "/absent", "S2_TEST_LEAF": os.environ["S2_TEST_LEAF"]}


def invoke(lane, row, *, cluster="red", node="n1", error=0, reconcile=False):
    before = files()
    r = subprocess.run([host, "s3-v0", cluster, node, lane], env=env, cwd=data,
                       input=json.dumps(row), text=True, capture_output=True, timeout=45)
    assert r.returncode == error, r
    if error:
        assert "anchor=" not in r.stderr
        assert not r.stdout and files() == before, r
        return
    pack = json.loads(r.stdout)
    assert pack["version"] == 0 and len(pack["results"]) == 1
    response, = pack["results"]
    if not response["effect"] and not reconcile:
        assert files() == before, r
    if response["effect"].startswith("start "):
        ident = response["value"]
        pid = re.search(r"anchor=\d+ probe=(\d+) " + re.escape(args.manifest), r.stderr)[1]
        assert f"budget verified: pid={pid} pids.current=1 pids.max=1" in r.stderr
        assert f"reaped probe={pid} status=37" in r.stderr
        assert "reaped SIGKILL" in r.stderr and "reply=stale" in r.stderr
        record = f"{ident}|{pid}|ABC|37"
        assert (data / "snapshot").read_text() == record
        assert not (data / "root").exists()
        assert invoke("observed", inputs["auth"][0])["value"] == record
        print(f"{record} reaped, worker recovered, budget verified")
    else:
        assert not r.stderr, r
    return response


def files(directory=None):
    return {p.name: (p.stat().st_ino, p.read_bytes()) for p in (directory or data).iterdir()
            if p.name in ("identity", "snapshot", "pod.json", "pod.next", "reaped")}


def deliver(lane, index):
    results = packs[lane]["results"]
    assert index == len(results)
    results.append(invoke(lane, inputs[lane][index]))


os.umask(0o077)
with tempfile.TemporaryDirectory() as directory:
    data = Path(directory)
    subprocess.run([host, "start", "red"], env=env, cwd=data, input=b"", check=True, timeout=45)
    deliver("resource", 0)
    deliver("auth", 0)
    deliver("auth", 1)
    request = inputs["attempt"][0]
    invoke("attempt", request, cluster="blue", error=65)
    invoke("attempt", request, node="n2", error=65)
    assert invoke("attempt", dict(request, node="n2"))["code"] == "denied"
    assert invoke("auth", dict(inputs["auth"][0], uid="other"))["code"] == "denied"
    assert invoke("resource", dict(inputs["resource"][0], value="n2"))["code"] == "stale"
    assert invoke("auth", dict(inputs["auth"][0], principal="system:node:n2"))["code"] == "denied"
    deliver("attempt", 0)
    deliver("attempt", 1)
    deliver("resource", 1)
    deliver("resource", 2)
    assert invoke("attempt", dict(request, attempt=2))["code"] == "stale"
    deliver("attempt", 2)
    deliver("attempt", 3)
    assert invoke("attempt", request)["code"] == "stale"
    state = data / "pod.json"
    saved = json.loads(state.read_text())
    assert saved["phase"] == "Running" and saved["observed"].startswith("u1/2|")
    state.write_text(json.dumps(dict(saved, starting=True)))
    invoke("attempt", request, error=75)
    state.write_text(json.dumps(saved))
    deliver("resource", 3)
    assert not (data / "snapshot").exists()
    deliver("resource", 4)
    deliver("resource", 5)
    deliver("auth", 2)
    assert invoke("observed", inputs["auth"][0]) == dict(code="denied", value="", effect="", retry="none")
    assert invoke("attempt", dict(request, uid="u2"))["code"] == "denied"
    assert invoke("attempt", request)["code"] == "stale"
    final = json.loads(state.read_text())
    assert final["uid"] == "u2" and final["assigned"] == "n2" and not final["observed"]
    for name, pack in packs.items():
        expected = json.loads((fixtures / "golden" / f"{name}.json").read_text())
        assert json.dumps(pack, sort_keys=True) == json.dumps(expected, sort_keys=True), pack
        print(name, "matches v0:", [r["code"] for r in pack["results"]])
    print("identity, authorization, revision collision, pending start and UID reuse checks passed")


def crash(phase, case):
    """Kill the lock holder at a flushed barrier, before any client response."""
    cut = case["decisions"][0]
    marker = "fragment" if cut == 2 else "synced"
    cmd = [host, "s4-attempt", "red", "n1", phase, case["token"]]
    with subprocess.Popen(cmd, env=env, cwd=data, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            p.stdin.write(json.dumps(request).encode())
            p.stdin.close()
            p.stdin = None
            assert select.select([p.stdout], [], [], 45)[0], "missing barrier"
            barrier = p.stdout.readline()
            assert barrier == f"{marker}-{phase}\n".encode(), barrier
        finally:
            p.kill()
            out, err = p.communicate(timeout=45)
        assert p.returncode == -signal.SIGKILL and not out, (p.returncode, out, err)
    return err.decode()


def reject_bad_evidence():
    # Preserve the actual crash image for the recovery test.
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory)
        for name in files():
            shutil.copyfile(data / name, copy / name)
        snapshot = copy / "snapshot"
        record = snapshot.read_bytes()
        receipt = copy / "reaped"

        def refuse(row):
            before = files(copy)
            result = subprocess.run([host, "s3-v0", "red", "n1", "attempt"], cwd=copy,
                                    env=env, input=json.dumps(row), capture_output=True,
                                    text=True, timeout=45)
            assert result.returncode == 75 and not result.stdout and not result.stderr, result
            assert files(copy) == before

        refuse(dict(request, revision=2))
        refuse(dict(request, node="n2"))
        refuse(dict(request, uid="u2"))
        refuse(dict(request, attempt=2))
        refuse(dict(request, op="exit"))
        for bad in (b"u1/1|1|A|running", b"u1/2|1|ABC|37", b"u1/1|1|ABC|37"):
            snapshot.write_bytes(bad)
            refuse(request)
        snapshot.write_bytes(record)
        receipt.write_bytes(receipt.read_bytes()[:-1])
        refuse(request)
        receipt.unlink()
        refuse(request)


def attempt_cut(phase, case):
    subprocess.run([host, "start", "red"], env=env, cwd=data, input=b"", check=True, timeout=45)
    invoke("resource", inputs["resource"][0])
    state = data / "pod.json"
    snapshot = data / "snapshot"
    receipt = data / "reaped"
    staged = data / "pod.next"
    before = state.read_bytes()
    cut = case["decisions"][0]
    if cut == 0:
        # Delivered control. Real CLI exit, then a new client reads the result.
        assert invoke("attempt", request)["code"] == "ok"
        outcome = "answered"
    else:
        err = crash(phase, case)
        saved = json.loads(state.read_text())
        assert staged.exists() == (cut == 2)
        if phase == "pending":
            assert not err and not snapshot.exists() and not receipt.exists()
            if cut == 1:
                assert saved["starting"] and saved["attempt"] == 1 and not saved["observed"]
                for _ in range(2):
                    invoke("attempt", request, error=75)
                return "pending, no exit evidence, refused twice, launches=0"
            assert state.read_bytes() == before
            fragment = json.loads(staged.read_bytes() + b"}")
            assert fragment["starting"] and fragment["attempt"] == 1
            assert invoke("attempt", request)["code"] == "ok"
            outcome = "pending fragment ignored, retry launched"
        else:
            pid, = re.findall(r"anchor=\d+ probe=(\d+) " + re.escape(args.manifest), err)
            assert f"budget verified: pid={pid} pids.current=1 pids.max=1" in err
            assert f"reaped probe={pid} status=37" in err
            assert snapshot.read_text() == f"u1/1|{pid}|ABC|37"
            assert saved["starting"] == (cut == 2)
            if cut == 2:
                assert staged.read_bytes() + b"}" == receipt.read_bytes()
                assert not saved["observed"]
                reject_bad_evidence()
                response = invoke("attempt", request, reconcile=True)
                assert response == dict(code="duplicate", value="u1/1", effect="", retry="none")
                outcome = "terminal fragment reconciled"
            else:
                outcome = "terminal reply lost"
    assert not staged.exists() and not (data / "root").exists()
    assert state.read_bytes() == receipt.read_bytes()
    saved = json.loads(state.read_text())
    assert not saved["starting"] and saved["observed"] == snapshot.read_text()
    assert invoke("attempt", request)["code"] == "duplicate"
    assert invoke("observed", inputs["auth"][0])["value"] == saved["observed"]
    assert not (Path(env["S2_TEST_LEAF"]) / "cgroup.procs").read_text()
    return outcome + ", ABC/37, duplicate, launches=1"


for case in json.loads((fixtures / "s4.json").read_text())["cases"]:
    for phase in (["terminal"] if case["decisions"][0] == 0 else ["pending", "terminal"]):
        outcomes = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as directory:
                data = Path(directory)
                outcomes.append(attempt_cut(phase, case))
        assert outcomes[0] == outcomes[1]
        print("S4 attempt twice", case["token"], phase, outcomes[0])
