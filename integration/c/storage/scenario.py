"""One controlled sync delay against the real node, in disposable namespaces."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess as sp
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent/"endurance")]
import endurance  # noqa: E402
import fixtures  # noqa: E402
from attribution import attribute, parse  # noqa: E402

SERVER = "service-server"
STARTUP = "poll(&startup, 1, policy.deadline) == 1"
# The worker's marker sync runs in the sandbox root, where /proc is hidden.
MARKER = "runtime-create", "hidden"
# The server's checkpoint sync just after the sandbox prints B.
AFTER_B = 9
SCENARIOS = {
    "control": ("wal", 0),
    "wal-short": ("wal", 2000),
    "wal-timeout": ("wal", 17000),
    "stopped-server": ("stop", 17000),
    "marker-short": ("startup", *MARKER, 4000, 0),
    "marker-timeout": ("startup", *MARKER, 12000, 0),
    "start-stall": ("startup", SERVER, "pending", 17000, AFTER_B),
}


class Node(endurance.Node):
    def __init__(self, args, root, sync):
        super().__init__(args, root)
        self.sync = sync
        self.env |= dict(LD_PRELOAD=str(sync/"delay.so"), BK_SYNC_DIR=str(sync))

    def arm(self, role, target, ms, skip=0):
        (self.sync/"arm.new").write_text(f"{role} {target} {ms} {skip}\n")
        os.replace(self.sync/"arm.new", self.sync/"arm")

    def syncs(self):
        # Only complete lines. A record may be in flight.
        text = (self.sync/"log").read_text() if (self.sync/"log").exists() else ""
        return parse(text[:text.rfind("\n")+1])

    def timed(self, *args):
        start = time.monotonic()
        try:
            self.call(*args)
            error = None
        except OSError as caught:
            error = f"{type(caught).__name__}: {caught}"
        return start, time.monotonic(), error


def requests(node, kind, ms):
    """Hold the API's WAL sync, or stop the API without touching storage, then read."""
    node.start()
    node.until(lambda: node.ready["server"] and node.reachable(), "first start")
    server, written = node.server[0], []
    for _ in range(3):
        node.write()
    # The driver records a write without a reply as uncertain only in this phase.
    node.phase("api", api_errors=True)

    def put():
        began = time.monotonic()
        node.write()
        written.extend((began, time.monotonic()))
    writer = threading.Thread(target=put)
    timer = None
    if kind == "wal":
        if ms:
            node.arm(SERVER, "store.wal", ms)
        writer.start()
        if ms:
            node.until(lambda: any(s.injected_ms == ms for s in node.syncs()), "armed WAL sync")
    else:
        os.kill(server, signal.SIGSTOP)
        timer = threading.Timer(ms / 1000, os.kill, (server, signal.SIGCONT))
        timer.start()
    start, end, error = node.timed("GET", endurance.DEPLOYMENTS)
    if timer:
        timer.join()
    else:
        writer.join()
    node.until(node.reachable, "API after the delay")
    cause = attribute(node.syncs(), SERVER, start, end)
    wrote = attribute(node.syncs(), SERVER, *written) if written else None
    outcome = dict(error=error, seconds=round(end - start, 3), cause=cause,
                   write_s=round(written[1] - written[0], 3) if written else None,
                   write_cause=wrote,
                   uncertain=node.uncertain is not None, same_server=node.server[0] == server)
    # Every acknowledged write must survive losing the supervisor.
    node.check_wal()
    node.group.kill()
    node.group.wait()
    node.reap()
    node.ready["server"] = 0
    node.start()
    node.until(lambda: node.ready["server"] and node.reachable(), "restart")
    pods = {p["metadata"]["name"]: p for p in node.items(endurance.LEDGER)}
    outcome["acked"] = node.checks.get("acked", 0)
    # A write without a reply may have landed or not, but must match one of the two.
    if node.uncertain:
        name, after = node.uncertain
        outcome["uncertain_landed"] = name in pods and pods[name]["status"].get("phase", "") == after
        assert outcome["uncertain_landed"] or name not in pods, pods.get(name)
    outcome["durable"] = all(pods[name]["metadata"]["resourceVersion"] == row[1]
                             for name, row in node.ledger.items() if row)
    return outcome


def startup(node, role, target, ms, skip):
    """Delay syncs during the sandbox preflight and watch the harness's 15 second limit."""
    node.arm(role, target, ms, skip)
    start, seen = time.monotonic(), []
    node.start()

    def settled():
        if not seen and any(STARTUP in line for line in node.errors):
            seen.append(time.monotonic())
        return seen or (node.ready["server"] and node.reachable())
    try:
        node.until(settled, "first start")
        error = STARTUP if seen else None
        end = seen[0] if seen else time.monotonic()
    except AssertionError as caught:
        error, end = str(caught), time.monotonic()
    # The anchor's own limit is 10 seconds. The harness starts its 15 with the node.
    window = (end - 10 if seen else start, end)
    syncs = node.syncs()
    return dict(error=error, seconds=round(end - start, 3), serving=bool(node.ready["server"]),
                fired=sum(s.injected_ms > 0 for s in syncs),
                cause=attribute(syncs, role, *window) if error else None)


def inner(name, base):
    if os.getpid() != 1 or socket.if_nameindex() != [(1, "lo")]:
        raise SystemExit("disposable namespaces required")
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    root = base/"node"
    root.mkdir(mode=0o700)
    fixtures.provision(root)
    args = SimpleNamespace(profile="smoke", binary=str(base/"bloodkube"), seed=11,
                           progress=str(base/"progress"))
    kind, *rest = SCENARIOS[name]
    node, result = Node(args, root, base/"sync"), None
    try:
        sp.run([node.exe, "apply", "red", "n1", "combined", "linux/amd64" if os.uname().machine == "x86_64"
                else "linux/arm64"], cwd=root, env=node.env, stdout=sp.DEVNULL, check=True, timeout=60)
        result = startup(node, *rest) if kind == "startup" else requests(node, kind, *rest)
    except BaseException as error:
        result = dict(harness_error=endurance.describe(error))
    result["diagnostics"] = list(node.errors)[-6:]
    result["syncs"] = sorted({f"{s.role} {s.target}" for s in node.syncs()})
    result["max_uninjected_ms"] = round(max([(s.end - s.start) * 1000 for s in node.syncs()
                                            if not s.injected_ms and s.rc is not None], default=0), 3)
    (base/"result").write_text(json.dumps(result))
    os._exit(0)


def run(name, binary, state_dir=None):
    base = Path(tempfile.mkdtemp(prefix="bk-sync-", dir=state_dir))
    try:
        (base/"sync").mkdir()
        sp.run(["cc", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-o", base/"sync/delay.so",
                HERE/"delay.c", "-ldl"], check=True)
        shutil.copyfile(binary, base/"bloodkube")
        (base/"bloodkube").chmod(0o500)
        child = sp.run(["unshare", "-Urnpf", "--mount-proc", "--kill-child", sys.executable, "-B", __file__,
                        "--inner", name, str(base)], stdin=sp.DEVNULL, capture_output=True, text=True, timeout=120)
        if not (base/"result").exists():
            return dict(harness_error=f"exit {child.returncode}: {child.stderr[-2000:]}")
        return json.loads((base/"result").read_text())
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inner", nargs=2, required=True)
    name, base = p.parse_args().inner
    inner(name, Path(base))
