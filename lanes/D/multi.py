"""Real cgroup v2 and namespace integration, in a new delegated user scope."""
import json
import os
from pathlib import Path
import signal
import subprocess
import uuid
import time
import sys
from pressure import trigger_oom

assert sys.argv[1:] in ([], ["--integrated"])
worker = ["../bloodkube", "runtime"] if sys.argv[1:] else ["../worker"]
signal.alarm(90)
cwd = Path("multi")
cwd.mkdir()
budgets = [
    dict(uid="alpha", pids=24, memoryMiB=96, cpuMillis=250),
    dict(uid="beta", pids=32, memoryMiB=128, cpuMillis=500),
    dict(uid="ceiling", pids=12, memoryMiB=64, cpuMillis=100),
]
(cwd / "pods.json").write_text(json.dumps(budgets))


def start(capture=False, history=32):
    name = "bkd-" + uuid.uuid4().hex
    return subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet",
                             "--unit=" + name, "-p", "Delegate=yes",
                             *worker, "manage"], cwd=cwd, stdin=subprocess.PIPE,
                            env=dict(os.environ, BKD_HISTORY_MAX_COUNT=str(history)),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE if capture else None, text=True)


def event(uid, attempt, code, op="assign"):
    msg = dict(op=op, uid=uid, node="n1", attempt=attempt, revision=attempt)
    print(json.dumps(msg), file=manager.stdin, flush=True)
    line = manager.stdout.readline()
    assert line, manager.poll()
    reply = json.loads(line)
    assert reply["code"] == code, reply
    return reply


def state(uid):
    return json.loads((cwd / ("pod-" + uid) / "journal").read_text())


def membership(pid):
    path = Path(f"/proc/{pid}/cgroup").read_text().strip().split("::")[1]
    return Path("/sys/fs/cgroup" + path)


def verify(uid, budget):
    s = state(uid)
    leaf = membership(s["pid"])
    assert leaf.name == "pod-" + uid and leaf.parent.name.startswith("bkd-")
    assert (leaf / "pids.max").read_text().strip() == str(budget["pids"])
    assert int((leaf / "memory.max").read_text()) == budget["memoryMiB"] * 1048576
    assert (leaf / "cpu.max").read_text().strip() == f'{budget["cpuMillis"] * 100} 100000'
    assert len((leaf / "cgroup.procs").read_text().split()) >= 3
    assert (cwd / leaf.name / "claim/marker").read_text() == uid
    assert s["status"] == -1 and s["logs"] == "AB"
    print(uid, s["pid"], leaf.name, "limits verified", flush=True)
    return leaf


def ceiling(leaf):
    # Only the disposable test child joins this otherwise idle Pod.
    tester = os.fork()
    if tester == 0:
        (leaf / "cgroup.procs").write_text("0")
        # Bounded CPU workload under the 100m budget.
        assert sum(range(8000000)) == 31999996000000
        children = []
        rx, tx = os.pipe()
        try:
            for _ in range(13):
                try:
                    pid = os.fork()
                except BlockingIOError:
                    assert int((leaf / "pids.current").read_text()) == 12
                    break
                if pid == 0:
                    os.close(tx)
                    os.read(rx, 1)
                    os._exit(0)
                children.append(pid)
            else:
                raise AssertionError("PID limit missing")
        finally:
            os.close(tx)
            for pid in children:
                os.waitpid(pid, 0)
        os._exit(0)
    assert os.waitpid(tester, 0)[1] == 0
    assert int((leaf / "pids.events").read_text().split()[1]) > 0
    stats = dict(line.split() for line in (leaf / "cpu.stat").read_text().splitlines())
    assert int(stats["nr_throttled"]) > 0
    print("kernel denied fork at pids.max=12, CPU throttled periods", stats["nr_throttled"], flush=True)


def shutdown():
    manager.stdin.close()
    assert manager.wait(timeout=12) == 0


# A private cgroup namespace is not required. Refuse an ordinary invocation
# before touching the host hierarchy or creating a Pod directory.
for args in (["manage"], ["pod", "alpha"]):
    refused = subprocess.run([*worker, *args], cwd=cwd, input=b"", capture_output=True)
    assert refused.returncode != 0 and not (cwd / "pod-alpha").exists()

manager = start()
try:
    event("missing", 1, "unknownPod")
    event("alpha", 1, "ok")
    event("beta", 1, "ok")
    a = verify("alpha", budgets[0])
    b = verify("beta", budgets[1])
    assert a.parent == b.parent
    other = state("beta")
    first = state("alpha")
    event("alpha", 1, "duplicate")
    assert state("alpha") == first
    ceiling(a.parent / "pod-ceiling")
    event("alpha", 2, "ok")
    assert verify("alpha", budgets[0]) == a
    assert state("alpha")["generation"] == 2
    assert event("alpha", 1, "stale", "exit")["value"] == "alpha/2"
    event("alpha", 2, "ok", "exit")
    assert state("alpha")["status"] == 37 and not (cwd / "pod-alpha/root").exists()
    assert state("beta") == other and membership(other["pid"]) == b
finally:
    shutdown()
assert state("beta")["status"] == 37
assert not a.exists() and not b.exists()
manager = start()
try:
    event("alpha", 2, "duplicate")
    event("beta", 2, "ok")
    verify("beta", budgets[1])
    assert state("beta")["generation"] == 2
finally:
    shutdown()
print("independent replacement, stale exit, replay and cgroup cleanup passed")

# The manager must recover without a follow-up request. Wait on stderr
# transitions so the test never advances the manager's command stream.
def expect(fragment):
    for line in manager.stderr:
        if fragment in line:
            print(line.strip(), flush=True)
            return line
    raise AssertionError(fragment)


def parent(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("PPid:"):
            return int(line.split()[1])
    raise AssertionError(pid)


policy = dict(uid="alpha", periodMs=60, timeoutMs=1000, startupDeadlineMs=4000,
              startupSuccesses=2, readinessSuccesses=3, readinessFailures=2,
              livenessFailures=6)
(cwd / "probes.json").write_text(json.dumps([policy]))
manager = start(capture=True)
try:
    event("beta", 3, "ok")
    sibling = state("beta")
    event("alpha", 3, "ok")
    before = state("alpha")
    uid = cwd / "pod-alpha"
    marker = uid / "claim/marker"
    inode = marker.stat().st_ino
    expect(f'pid={before["pid"]} samples=2')
    expect(f'adopted={before["pid"]} ready=1')
    os.kill(parent(before["pid"]), signal.SIGKILL)
    expect("reason=Interrupted")
    expect("pod-alpha anchor=")
    expect("samples=2")
    expect("ready=1")
    recovered = state("alpha")
    assert recovered["pid"] != before["pid"]
    assert recovered["generation"] == before["generation"] + 1
    assert recovered["active"] == before["active"]
    assert json.loads((uid / f'exit-{before["generation"]}').read_text())["status"] == -2
    projection = uid / "root/etc/resolv.conf"
    hidden = uid / "hidden"
    projection.rename(hidden)
    expect(f'adopted={recovered["pid"]} ready=0')
    hidden.rename(projection)
    expect(f'adopted={recovered["pid"]} ready=1')
    assert state("alpha") == recovered
    projection.unlink()
    expect(f'pid={recovered["pid"]} liveness failures=6')
    expect("reason=Interrupted")
    expect("pod-alpha anchor=")
    expect("samples=2")
    expect("ready=1")
    final = state("alpha")
    assert final["generation"] == recovered["generation"] + 1
    assert final["pid"] != recovered["pid"] and final["active"] == before["active"]
    assert marker.stat().st_ino == inode
    assert state("beta") == sibling and membership(sibling["pid"]).name == "pod-beta"
    event("alpha", 3, "duplicate")
    event("alpha", 3, "ok", "exit")
finally:
    shutdown()
print("idle anchor recovery, readiness recovery and liveness restart passed")

# A real cgroup group kill must be attributed to the right generation.
manager = start(capture=True, history=2)
try:
    event("beta", 4, "ok")
    sibling = state("beta")
    event("ceiling", 1, "ok")
    leaf = membership(state("ceiling")["pid"])
    assert leaf.parent == membership(sibling["pid"]).parent
    expect(f'pid={state("ceiling")["pid"]} stdout=B')
    for delay in (100, 200):
        before = state("ceiling")
        started = time.monotonic()
        trigger_oom(leaf)
        expect(f"reason=OOMKilled backoff_ms={delay}")
        event("beta", 4, "duplicate")
        expect("pod-ceiling anchor=")
        assert time.monotonic() - started >= delay / 1000
        report = json.loads((cwd / "pod-ceiling/failure.json").read_text())
        assert report["reason"] == "OOMKilled" and report["oomKills"] > 0
        assert report["backoffMs"] == delay
        expect("stdout=B")
        event("ceiling", 1, "duplicate")
        after = state("ceiling")
        assert after["generation"] == before["generation"] + 1
        archived = json.loads((cwd / "pod-ceiling" / f'exit-{before["generation"]}').read_text())
        assert archived == dict(before, status=-3)
        assert state("beta") == sibling
    os.kill(parent(after["pid"]), signal.SIGKILL)
    expect("reason=Interrupted")
    expect("pod-ceiling anchor=")
    expect("stdout=B")
    event("ceiling", 1, "duplicate")
    assert json.loads((cwd / "pod-ceiling/exit-3").read_text())["status"] == -2
    report = json.loads((cwd / "pod-ceiling/failure.json").read_text())
    assert report["reason"] == "Interrupted" and report["oomKills"] == 0
    # EOF while the manager is backing off. A new manager must still
    # archive the exact unfinished generation as OOMKilled.
    trigger_oom(leaf)
    expect("reason=OOMKilled backoff_ms=800")
finally:
    shutdown()
assert (cwd / "pod-ceiling/oom-checkpoint").samefile(cwd / "pod-ceiling/checkpoint")
manager = start(capture=True, history=2)
try:
    expect("stdout=B")
    event("ceiling", 1, "duplicate")
    assert json.loads((cwd / "pod-ceiling/exit-4").read_text())["status"] == -3
    assert state("ceiling")["generation"] == 5
finally:
    shutdown()
assert sorted(p.name for p in (cwd / "pod-ceiling").glob("exit-*")) == ["exit-4", "exit-5"]
print("kernel OOM, exponential backoff, ordinary SIGKILL and mid-backoff manager restart passed")

if sys.argv[1:]:
    # The combined executable carries no OCI provider. Selecting an image must
    # be refused for that reason, never run as the embedded fixture.
    (cwd / "pods.json").write_text(json.dumps([dict(budgets[0], uid="oci")]))
    (cwd / "probes.json").unlink()  # names Pods that are no longer configured
    (cwd / "pod-oci").mkdir()
    (cwd / "pod-oci/image.json").write_text(json.dumps(dict(
        layout="/unused", entrypoint=[], args=[], segmentBytes=4096, segments=2)))
    manager = start(capture=True)
    try:
        event("oci", 1, "imageError")
        expect("built without the OCI image provider")
        refused = state("oci")
        assert refused["pid"] == 0 and refused["status"] == 126
        assert not (cwd / "pod-oci/root").exists()
    finally:
        shutdown()
    print("combined executable refused an OCI image without running the fixture")
