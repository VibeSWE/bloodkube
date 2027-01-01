"""C11: endurance of the combined binary in disposable user, PID, mount and network namespaces.

The outer process creates the namespaces and always leaves a report. The inner
process is PID 1 there, so any process the node leaks is reparented to it.
"""
import argparse
from collections import deque
from contextlib import contextmanager
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import random
import re
import shutil
import signal
import socket
import ssl
import subprocess as sp
import sys
import tempfile
import threading
import time
import traceback
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT/"integration"), str(ROOT/"lanes/F")]
import fixtures  # noqa: E402
from clients import watch  # noqa: E402
from gate import CHURN, PROFILES, ROLES, SCHEMA, evaluate, plateau  # noqa: E402

PODS = fixtures.PODS
POD = PODS + "/demo-0"
DEPLOYMENTS = "/apis/apps/v1/namespaces/ns/deployments"
REPLICAS = "/apis/apps/v1/namespaces/ns/replicasets"
SERVICES = "/api/v1/namespaces/ns/services"
SLICES = "/apis/discovery.k8s.io/v1/namespaces/ns/endpointslices"
LEDGER = "/api/v1/namespaces/ack/pods"
SEVERITY = ("steady", "worker", "churn", "slow", "api", "cold")
CHECKPOINT = (0x314b434150414b42, 0x324b434150414b42)
CRASH_BUDGET = 3  # the supervisor gives up after this many child crashes


def number(uid):
    """UIDs are u<revision>, so one watermark fences every retired identity."""
    return int(uid.removeprefix("u"))


def uid(obj):
    return obj["metadata"]["uid"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Histogram:
    """Constant memory. Quantiles are bucket upper bounds, at most 5% high."""
    def __init__(self):
        self.rows, self.count, self.max = {}, 0, 0.0

    def add(self, ms):
        key = math.ceil(math.log(max(ms, .01), 1.05))
        self.rows[key] = self.rows.get(key, 0) + 1
        self.count += 1
        self.max = max(self.max, ms)

    def quantile(self, q):
        rank = math.ceil(q * self.count)
        for key in sorted(self.rows):
            rank -= self.rows[key]
            if rank <= 0:
                return min(1.05**key, self.max)

    def summary(self):
        out = dict(count=self.count)
        if self.count:
            out |= {k: round(self.quantile(q), 2) for k, q in (("p50", .5), ("p99", .99), ("p999", .999))}
            out["max"] = round(self.max, 2)
        return out


def read_wal(path):
    """Independent reader of committed revisions. Returns (checkpoint revision, {rv: event})."""
    data, pos, base, rows = path.read_bytes(), 0, 0, {}
    if len(data) >= 8 and int.from_bytes(data[:8], "little") in CHECKPOINT:
        size = int.from_bytes(data[8:16], "little")
        base, pos = json.loads(data[24:24+size])["revision"], 24 + size
    while pos + 16 <= len(data):
        size = int.from_bytes(data[pos:pos+8], "little")
        if pos + 16 + size > len(data):
            break
        event = json.loads(json.loads(data[pos+16:pos+16+size])["command"]["value"])
        rows[event["obj"]["rv"]] = event
        pos += 16 + size
    return base, rows


def mount_table(text):
    """Identify each mountinfo row by mount ID, parent, device, mountpoint, own options and type.

    Root and superblock options are left out, since the host can change them from outside.
    """
    rows = set()
    for line in text.splitlines():
        left, right = line.split(" - ", 1)
        ident, parent, device, _, point, options = left.split()[:6]
        rows.add((int(ident), int(parent), device, re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), point),
                  options, right.split()[0]))
    return rows


def check_mounts(before, now, state):
    """Return inherited mounts the host removed. Any other change is a failure.

    The namespace starts with copies of the host's mounts. They are locked, so the
    node cannot unmount them, but removing a mountpoint directory detaches it in every
    namespace. The mounts below the state directory and /proc never have that excuse.
    """
    added, lost = now - before, before - now
    assert not added, f"mounts left behind: {sorted(added)}, missing: {sorted(lost)}"
    state = Path(state)
    needed = [m for m in lost if Path(m[3]) == Path("/proc") or state.is_relative_to(m[3])
              or Path(m[3]).is_relative_to(state)]
    assert not needed, f"mounts in use disappeared: {sorted(needed)}"
    return lost


def describe(caught):
    """Name the failed check even when its assertion carries no message."""
    frames = [f for f in traceback.extract_tb(caught.__traceback__) if f.filename == __file__]
    text = str(caught) or (f"no message, failed at `{frames[-1].line}`" if frames else "no message")
    return f"{type(caught).__name__}: {text} at {' > '.join(f'{f.name}:{f.lineno}' for f in frames)}"


class Node:
    def __init__(self, args, root):
        self.p = PROFILES[args.profile]
        self.args, self.root, self.work = args, root, root/"workload"
        self.exe = Path(args.binary)
        self.env = dict(PATH="/absent", HOME="/absent", OPENSSL_MODULES="/absent", OPENSSL_CONF="/absent")
        self.random = random.Random(args.seed)
        self.cond = threading.Condition()
        self.server = self.worker = (0, 0)
        self.ready = dict(server=0, worker=0)
        self.errors = deque(maxlen=80)
        self.phases = deque([(0.0, "steady", False, False)], maxlen=256)
        self.failure = None
        self.stop, self.flowing = threading.Event(), threading.Event()
        self.locks = dict(api=threading.Lock(), data=threading.Lock(), write=threading.Lock())
        self.latency = {k: Histogram() for k in (*SEVERITY, "write", "data")}
        self.api_retired = self.data_retired = 0
        self.stall = (0.0, 0.0)
        self.last_fast = 0.0
        self.ledger, self.uncertain, self.pending_acks, self.acked_rv = {}, None, [], 0
        self.sequence = 0
        self.checks, self.events, self.slow = {}, {}, []
        self.series = {role: [] for role in ROLES}
        self.peak_total = 0
        self.restart_max = 0.0
        self.crashes = self.server_starts = 0
        self.wal = dict(rotations=0, checkpoint=0)
        self.slot_names = None
        self.group = None
        self.started = time.monotonic()
        self.boot = time.clock_gettime(time.CLOCK_BOOTTIME)
        self.log = open(args.progress, "w", buffering=1)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls.load_verify_locations(root/"ca.pem")
        self.tls.load_cert_chain(root/"admin.pem", root/"admin.key")

    # Evidence -----------------------------------------------------------
    def elapsed(self):
        return time.monotonic() - self.started

    def emit(self, kind, **fields):
        self.log.write(json.dumps(dict(t=round(self.elapsed(), 3), kind=kind, **fields)) + "\n")

    def count(self, name, n=1):
        with self.cond:
            self.checks[name] = self.checks.get(name, 0) + n

    def healthy(self):
        if self.failure:
            raise AssertionError(self.failure)
        assert self.group.poll() is None, f"supervisor exited {self.group.returncode}: {list(self.errors)[-8:]}"

    def until(self, predicate, what, timeout=15):
        deadline = time.monotonic() + timeout
        while True:
            self.healthy()
            value = predicate()
            if value:
                return value
            assert time.monotonic() < deadline, "timeout: " + what
            time.sleep(.02)

    # A request is judged against every phase it overlapped.
    def phase(self, name, api_errors=False, data_errors=False):
        with self.cond:
            self.phases.append((time.monotonic(), name, api_errors, data_errors))

    def overlap(self, start, end):
        with self.cond:
            rows = list(self.phases)
        spans = zip(rows, rows[1:] + [(float("inf"),)])
        hit = [row for row, after in spans if row[0] <= end and after[0] >= start]
        return (max((r[1] for r in hit), key=SEVERITY.index), any(r[2] for r in hit), any(r[3] for r in hit))

    @contextmanager
    def during(self, name, **errors):
        self.phase(name, **errors)
        yield
        self.healthy()
        self.phase("steady")

    # API ----------------------------------------------------------------
    def call(self, method, path, body=None):
        raw = socket.create_connection(("127.0.0.1", self.server[1]), timeout=15)
        with self.tls.wrap_socket(raw, server_hostname="red.bk.test") as link:
            conn = http.client.HTTPConnection("red.bk.test")
            conn.sock = link
            conn.request(method, path, None if body is None else json.dumps(body),
                         {"Content-Type": "application/json"})
            with conn.getresponse() as reply:
                return reply.status, json.loads(reply.read())

    def api(self, method, path, body=None, code=200):
        status, data = self.call(method, path, body)
        assert status == code, (method, path, status, data)
        if method != "GET" and code < 300:
            self.acknowledge(data, method)
        return data

    def items(self, path):
        return self.api("GET", path)["items"]

    def acknowledge(self, obj, method):
        # DELETE returns the tombstone with its own commit revision.
        rv = int(obj["metadata"]["resourceVersion"])
        with self.cond:
            self.pending_acks.append((rv, uid(obj), "DELETED" if method == "DELETE" else ""))
            self.acked_rv = max(self.acked_rv, rv)
        self.count("acked")

    # Background traffic ---------------------------------------------------
    def loop(self, name, interval, step):
        """Run one step per tick. Ticks missed behind a slow step stay due."""
        due = time.monotonic()
        try:
            while not self.stop.is_set():
                if not self.flowing.is_set():
                    self.flowing.wait(.1)
                    due = time.monotonic()
                    continue
                delay = due - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                with self.locks[name]:
                    if self.flowing.is_set():
                        step()
                due = max(due + interval, time.monotonic())
        except BaseException as error:
            self.failure = self.failure or f"{name} traffic: {error!r}"

    def observe(self, start, interval):
        end = time.monotonic()
        ms = (end - start) * 1000
        name, *_ = self.overlap(start, end)
        # Add the requests an open-loop client would have queued behind this one.
        row = self.latency[name]
        while ms > 0:
            row.add(ms)
            ms -= interval * 1000
        if end - start > self.stall[0]:
            self.stall = (end - start, end)
        if end - start < .25:
            self.last_fast = end

    def probe_api(self):
        fence = self.api_retired
        path = (DEPLOYMENTS, PODS, SLICES)[self.checks.get("api_reads", 0) % 3]
        start = time.monotonic()
        try:
            status, data = self.call("GET", path)
            assert status == 200, (path, status, data)
        except (OSError, http.client.HTTPException, ValueError) as error:
            _, allowed, _ = self.overlap(start, time.monotonic())
            assert allowed, f"API unavailable outside a restart: {error!r}"
            self.count("api_restart_errors")
            time.sleep(.01)
            return
        self.observe(start, .05)
        self.count("api_reads")
        seen = [uid(o) for o in data["items"]] if path == PODS else \
            [e["targetRef"]["uid"] for o in data["items"] for e in o["endpoints"]] if path == SLICES else []
        for value in seen:
            assert number(value) > fence, f"retired {value} still listed by {path}, fence u{fence}"
            self.count("api_uid_fence")

    def probe_data(self):
        fence = self.data_retired
        start = time.monotonic()
        try:
            with socket.create_connection(("10.96.0.1", 8081), timeout=15) as link:
                value = link.recv(64).decode()
        except OSError:
            value = ""
        if not value:
            _, _, allowed = self.overlap(start, time.monotonic())
            assert allowed, "Service unavailable while its workload should be serving"
            self.count("data_gaps")
            return
        self.latency["data"].add((time.monotonic() - start) * 1000)
        assert number(value) > fence, f"Service reached retired {value}, fence u{fence}"
        self.count("data_uid_fence")

    def write(self):
        """One acknowledged mutation at a time over sixteen unmanaged Pods."""
        if self.uncertain:
            return
        self.sequence += 1
        name = f"a{self.sequence % 16}"
        old, phase = self.ledger.get(name), f"s{self.sequence}"
        if not old:
            args = "POST", LEDGER, dict(metadata=dict(name=name), spec=dict(nodeName="n9")), 201
            after = ""
        elif self.sequence % 7 == 0:
            args = "DELETE", f"{LEDGER}/{name}", dict(preconditions=dict(uid=old[0])), 200
            after = None
        else:
            args = ("PUT", f"{LEDGER}/{name}/status", dict(status=dict(phase=phase),
                    metadata=dict(name=name, resourceVersion=old[1])), 200)
            after = phase
        start = time.monotonic()
        try:
            obj = self.api(*args)
        except (OSError, http.client.HTTPException, ValueError) as error:
            _, allowed, _ = self.overlap(start, time.monotonic())
            assert allowed, f"write failed outside a restart: {error!r}"
            self.uncertain = (name, after)
            self.count("uncertain_writes")
            return
        if self.overlap(start, time.monotonic())[0] == "steady":
            self.latency["write"].add((time.monotonic() - start) * 1000)
        self.ledger[name] = None if after is None else (uid(obj), obj["metadata"]["resourceVersion"], after)

    @contextmanager
    def quiet(self, *names):
        names = names or tuple(self.locks)
        if len(names) == len(self.locks):
            self.flowing.clear()
        for name in names:
            self.locks[name].acquire()
        try:
            yield
        finally:
            for name in names:
                self.locks[name].release()
            self.flowing.set()

    def durable(self):
        """After any restart, every acknowledged write is present in the API and the WAL."""
        with self.locks["write"]:
            view = self.api("GET", LEDGER)
            assert int(view["metadata"]["resourceVersion"]) >= self.acked_rv, "revision regressed"
            live = {o["metadata"]["name"]: (uid(o), o["metadata"]["resourceVersion"],
                    o.get("status", {}).get("phase", "")) for o in view["items"]}
            maybe, after = self.uncertain or (None, None)
            for name in live.keys() | self.ledger.keys():
                want, got = self.ledger.get(name), live.get(name)
                if got != want:
                    committed = name == maybe and (got is None if after is None else got and got[2] == after)
                    assert committed, f"acknowledged write lost: {name} {want} became {got}"
                    self.ledger[name] = got
                    self.count("uncertain_committed")
                self.count("ack_rechecked")
            self.uncertain = None
            self.check_wal()
        self.count("ack_restarts")

    def check_wal(self):
        # A writer may append mid-read. Only acknowledgements taken first are required.
        with self.cond:
            acks, self.pending_acks = self.pending_acks, []
        base, rows = read_wal(self.root/"api/store.wal")
        if base != self.wal["checkpoint"]:
            self.wal["checkpoint"] = base
            self.wal["rotations"] += 1
        for rv, identity, action in acks:
            if rv <= base:
                self.count("ack_checkpointed")
                continue
            row = rows.get(rv)
            assert row and row["obj"]["uid"] == identity and (not action or row["action"] == action), \
                f"acknowledged revision {rv} missing from WAL: {row}"
            self.count("ack_wal_checked")

    # Processes ------------------------------------------------------------
    def start(self):
        self.crashes = 0
        self.server_starts += 1
        self.group = sp.Popen([self.exe, "start", "--controllers"], cwd=self.root, env=self.env,
                              stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, bufsize=0)
        for stream, sink in ((self.group.stdout, self.readiness), (self.group.stderr, self.diagnostics)):
            threading.Thread(target=sink, args=(stream,), daemon=True).start()

    def readiness(self, stream):
        for line in stream:
            fields = line.decode().split()
            if fields[:1] == ["ready"]:
                with self.cond:
                    setattr(self, fields[1], (int(fields[2]), int(fields[3])))
                    self.ready[fields[1]] += 1
        stream.close()

    def diagnostics(self, stream):
        for line in stream:
            self.errors.append(line.decode(errors="replace").rstrip()[:300])
        stream.close()

    def processes(self):
        rows = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit() or entry.name == "1":
                continue
            try:
                argv = (entry/"cmdline").read_bytes().decode().split("\0")[:-1]
                status = dict(line.split(":\t", 1) for line in (entry/"status").read_text().splitlines()
                              if ":\t" in line)
                # Kernel start time distinguishes an exec from a new process.
                born = int((entry/"stat").read_text().rsplit(")", 1)[1].split()[19]) / os.sysconf("SC_CLK_TCK")
                row = dict(pid=int(entry.name), born=born, argv=argv, state=status["State"][0],
                           rss=int(status.get("VmRSS", "0").split()[0]),
                           anon=int(status.get("RssAnon", "0").split()[0]),
                           threads=int(status["Threads"]), ppid=int(status["PPid"]), fds=len(os.listdir(entry/"fd")))
            except (FileNotFoundError, ProcessLookupError):
                continue
            # As init, reap what exited after its parent, such as a Service relay whose
            # network role stopped first. Live orphans and unreaped children still fail.
            if row["state"] == "Z" and int(status["PPid"]) == 1 and row["pid"] != self.group.pid:
                os.waitpid(row["pid"], 0)
                self.count("adopted_exits")
                continue
            tail = argv[1:3]
            row["role"] = ("supervisor" if row["pid"] == self.group.pid else
                           "server" if tail == ["service", "server"] else
                           "worker" if row["pid"] == self.worker[0] else
                           "anchor" if tail == ["runtime", "bound"] else
                           "network" if tail[:1] == ["network"] else
                           "sandbox" if argv[:1] == ["/probe"] else "unknown")
            rows.append(row)
        return rows

    def exact(self, roles):
        """Only the named roles, one process each, may exist once traffic stops."""
        rows = []

        def settled():
            rows[:] = self.processes()
            return sorted(r["role"] for r in rows) == sorted(roles) and all(r["state"] != "Z" for r in rows)
        try:
            self.until(settled, "process set")
        except AssertionError as error:
            raise AssertionError(f"{error}: wanted {roles}, found "
                                 f"{[(r['role'], r['pid'], r['ppid'], r['state'], r['argv'][:4]) for r in rows]}") from None
        self.count("process_sets")
        return {r["role"]: r for r in rows}

    def sample(self):
        with self.quiet():
            rows = self.exact(ROLES)
            assert self.ready["server"] == self.server_starts, "API restarted without an injected fault"
            assert socket.if_nameindex()[0] == (1, "lo") and len(socket.if_nameindex()) == 2
        now, boot = self.elapsed(), time.clock_gettime(time.CLOCK_BOOTTIME)
        for role, r in rows.items():
            self.series[role].append((now, boot - r["born"], (r["pid"], r["born"]),
                                      r["rss"], r["anon"], r["fds"], r["threads"]))
        total = sum(r["rss"] for r in rows.values())
        self.peak_total = max(self.peak_total, total)
        disk = sum(f.stat().st_blocks * 512 for f in self.root.rglob("*") if f.is_file())
        self.emit("sample", rss_kib=total, disk_bytes=disk, wal_bytes=(self.root/"api/store.wal").stat().st_size,
                  roles={k: [r["pid"], r["rss"], r["anon"], r["fds"], r["threads"]] for k, r in rows.items()},
                  checks=dict(self.checks))

    def network(self):
        return [json.loads(sp.check_output(["ip", "-j", *args], timeout=10) or b"[]") for args in
                (("addr",), ("rule",), ("route", "show", "table", "all"))]

    def clean_slot(self):
        """With no Pod, nothing but retained data and attempt archives may remain."""
        with self.quiet():
            self.exact(("supervisor", "server", "worker"))
            assert self.network() == self.baseline, "network resources left behind"
            self.clean_files()

    def clean_files(self):
        names = {p.name for p in self.work.iterdir()}
        archives = {n for n in names if n.startswith("exit-")}
        names -= archives
        assert not names & {"root", "pending", "input.json"}, names
        self.slot_names = self.slot_names or names
        assert names == self.slot_names, (names, self.slot_names)
        journal = json.loads((self.work/"journal").read_text())
        # Lane D retains the newest 32 attempts. These small embedded-probe
        # journals reach the count limit before the 64 KiB byte limit.
        last = journal["generation"]
        expected = {f"exit-{i}" for i in range(max(1, last - 31), last + 1)}
        assert archives == expected, f"missing {expected - archives}, unexpected {archives - expected}"
        now = mount_table(Path("/proc/self/mountinfo").read_text())
        lost = check_mounts(self.mounts, now, self.root)
        if lost:
            # Host paths stay out of the evidence.
            self.count("host_unmounts", len(lost))
            self.emit("host_unmounts", types=sorted(m[5] for m in lost))
            self.mounts = now
        retained = (self.work/"claim/marker").read_text()
        assert retained == self.marker, f"volume marker {self.marker} became {retained}"
        self.count("clean_slots")

    def identity(self):
        journal = json.loads((self.work/"journal").read_text())
        return journal["active"]["uid"], journal["pid"], os.readlink(f"/proc/{journal['pid']}/ns/net")

    def converged(self, newer=0):
        """One bound, Ready Pod above the fence, one endpoint naming it and the same live sandbox."""
        def look():
            pods, slices, apps = self.items(PODS), self.items(SLICES), self.items(DEPLOYMENTS)
            if len(pods) != 1 or len(slices) != 1 or not apps or apps[0]["status"]["readyReplicas"] != 1:
                return None
            value = uid(pods[0])
            if number(value) <= newer or pods[0]["status"]["conditions"][0]["status"] != "True":
                return None
            assert [e["targetRef"]["uid"] for e in slices[0]["endpoints"]] == [value]
            rs, = self.items(REPLICAS)
            assert pods[0]["metadata"]["ownerReferences"][0]["uid"] == uid(rs)
            assert rs["metadata"]["ownerReferences"][0]["uid"] == uid(apps[0])
            return value if self.identity()[0] == value else None
        return self.until(look, "Ready workload")

    # Workload churn -------------------------------------------------------
    def create(self, path, file):
        return self.api("POST", path, json.loads((HERE.parent/file).read_text()), code=201)

    def retired(self, value):
        """The server serializes convergence, so the next read must already exclude this UID."""
        self.api_retired = max(self.api_retired, number(value))

    def gone(self, value):
        self.data_retired = max(self.data_retired, number(value))
        status, data = self.call("DELETE", POD, dict(preconditions=dict(uid=value)))
        assert status in (404, 409), (status, data)
        self.count("stale_uid_rejected")

    def follow(self, events, target):
        """Consume the watch through the endpoint for target. Revisions must increase."""
        last = 0
        while True:
            event = json.loads(events.readline())
            rv = int(event["object"]["metadata"]["resourceVersion"])
            assert rv > last, "watch revision went backwards"
            last = rv
            seen = [e["targetRef"]["uid"] for e in event["object"].get("endpoints", [])]
            if event["type"] == "ADDED" and seen == [target]:
                self.count("watch_target")
                return
            assert event["type"] == "DELETED" or number(seen[0]) < number(target), event

    def churn(self, kind):
        old = self.identity()
        with self.during("churn", data_errors=True):
            rv = self.api("GET", SLICES)["metadata"]["resourceVersion"]
            with watch(self.root, self.server[1], SLICES, rv) as events:
                if kind == "replace":
                    self.api("DELETE", POD, dict(preconditions=dict(uid=old[0])))
                    self.retired(old[0])
                elif kind == "service":
                    self.api("DELETE", SERVICES + "/svc")
                    assert not self.items(SLICES) and self.identity() == old
                    self.refused()
                    self.create(SERVICES, "service.json")
                elif kind == "scale":
                    self.scale(0)
                    self.retired(old[0])
                    assert not self.items(PODS) and not self.items(SLICES)
                    self.clean_slot()
                    self.scale(1)
                else:
                    self.api("DELETE", DEPLOYMENTS + "/demo")
                    self.retired(old[0])
                    for path in (DEPLOYMENTS, REPLICAS, PODS, SLICES):
                        assert not self.items(path), path
                    self.clean_slot()
                    self.create(DEPLOYMENTS, "deployment.json")
                new = self.converged(0 if kind == "service" else number(old[0]))
                self.follow(events, new)
            if kind == "service":
                assert self.identity() == old, "Service churn replaced the sandbox"
            else:
                self.gone(old[0])
        return dict(old=old[0], new=new)

    def refused(self):
        try:
            with socket.create_connection(("10.96.0.1", 8081), timeout=5) as link:
                assert not link.recv(64), "withdrawn Service still answered"
        except ConnectionError:
            pass

    def scale(self, replicas):
        app, = self.items(DEPLOYMENTS)
        app["spec"]["replicas"] = replicas
        self.api("PUT", DEPLOYMENTS + "/demo", app)

    # Injected events --------------------------------------------------------
    def inject_slow(self):
        """Freeze the real network role or anchor while the controller needs it."""
        target = ("network", "anchor")[len(self.slow) % 2]
        old = self.identity()
        with self.locks["write"], self.during("slow", data_errors=True):
            # A reply precedes its convergence. This read waits out the last write,
            # so the deletion below is the only work to meet the frozen actuator.
            self.items(SLICES)
            # Relays inherit the network process argv. Let in-flight data
            # connections drain before identifying the long-lived process.
            # Resume traffic for the stall itself so recovery is measured.
            with self.locks["data"]:
                pid = self.exact(ROLES)[target]["pid"]
            self.stall = (0.0, 0.0)
            os.kill(pid, signal.SIGSTOP)
            began = time.monotonic()
            try:
                self.api("DELETE", SERVICES + "/svc")
                ack = time.monotonic() - began
                time.sleep(max(0, self.p["slow_s"] - ack))
            finally:
                os.kill(pid, signal.SIGCONT)
            resumed = time.monotonic()
            injected = resumed - began
            self.until(lambda: self.last_fast > resumed, "API recovery")
            row = dict(target=target, injected_ms=round(injected*1000, 1), ack_ms=round(ack*1000, 1),
                       observed_ms=round(self.stall[0]*1000, 1),
                       recovery_ms=round((self.last_fast - resumed)*1000, 1))
            assert not self.items(SLICES)
            self.refused()
            self.create(SERVICES, "service.json")
            self.converged()
            assert self.identity() == old, "slow actuator replaced the sandbox"
        self.slow.append(row)
        return row

    def restarted(self, role, trigger):
        before, old, began = self.ready[role], getattr(self, role)[0], time.monotonic()
        self.server_starts += role == "server"
        trigger(old)
        self.until(lambda: self.ready[role] > before, role + " restart")
        assert getattr(self, role)[0] != old
        if role == "server":
            self.until(self.reachable, "API after restart")
        self.restart_max = max(self.restart_max, time.monotonic() - began)
        return time.monotonic() - began

    def reachable(self):
        try:
            return self.call("GET", DEPLOYMENTS)[0] == 200
        except (OSError, http.client.HTTPException):
            return False

    def crash(self, pid):
        self.crashes += 1
        os.kill(pid, signal.SIGKILL)

    def inject_worker(self, crash=False):
        old = self.identity()
        with self.during("worker"):
            took = self.restarted("worker", self.crash if crash else lambda _: self.group.stdin.write(b"w"))
            assert self.converged() == old[0] and self.identity() == old
        return dict(seconds=round(took, 3))

    def inject_worker_crash(self):
        self.budget()
        return self.inject_worker(True)

    def inject_api(self):
        old = self.identity()
        with self.during("api", api_errors=True):
            took = self.restarted("server", lambda _: self.group.stdin.write(b"s"))
            assert self.converged() == old[0] and self.identity() == old
            self.durable()
        return dict(seconds=round(took, 3))

    def interrupt(self):
        """Acknowledge a Pod deletion, then pick an instant within its replacement."""
        old = self.identity()[0]
        self.api("DELETE", POD, dict(preconditions=dict(uid=old)))
        self.retired(old)
        delay = self.random.uniform(0, .4)
        time.sleep(delay)
        return old, delay

    def inject_api_crash(self):
        self.budget()
        with self.during("api", api_errors=True, data_errors=True):
            old, delay = self.interrupt()
            took = self.restarted("server", self.crash)
            new = self.converged(number(old))
            self.durable()
            self.gone(old)
        return dict(seconds=round(took, 3), delay=round(delay, 3), old=old, new=new)

    def budget(self):
        if self.crashes >= CRASH_BUDGET:
            self.run_event("cold")

    def inject_cold(self):
        """Kill the supervisor. Every descendant must exit by itself."""
        with self.during("cold", api_errors=True, data_errors=True):
            old = delay = None
            if self.events.get("cold", 0) % 2:
                old, delay = self.interrupt()
            else:
                keep = self.identity()[0]
            began = time.monotonic()
            before = dict(self.ready)
            self.group.kill()
            self.group.wait(timeout=6)
            self.reap()
            assert self.network() == self.baseline, "network survived supervisor loss"
            self.group.stdin.close()
            self.start()
            self.until(lambda: self.ready["server"] > before["server"], "cold API start")
            self.until(self.reachable, "API after cold start")
            new = self.converged(number(old) if old else 0)
            took = time.monotonic() - began
            self.restart_max = max(self.restart_max, took)
            if old:
                self.gone(old)
            else:
                assert new == keep, "cold start replaced a live Pod identity"
            out = sp.check_output([self.exe, "kubectl", "get", "pod", "ns/demo-0", str(self.server[1])],
                                  env=self.env, cwd=self.root, timeout=10)
            assert uid(json.loads(out)) == new
            self.durable()
        return dict(seconds=round(took, 3), interrupted=bool(old), delay=delay and round(delay, 3))

    def reap(self):
        deadline = time.monotonic() + 15
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if not pid:
                assert time.monotonic() < deadline, f"orphans survived the supervisor: {self.processes()}"
                time.sleep(.02)

    def run_event(self, kind):
        detail = getattr(self, "inject_" + kind)()
        self.events[kind] = self.events.get(kind, 0) + 1
        self.emit("event", event=kind, **detail)

    # Run ----------------------------------------------------------------------
    def setup(self):
        target = {"x86_64": "linux/amd64", "aarch64": "linux/arm64"}[platform.machine()]
        for _ in range(2):
            sp.run([self.exe, "apply", "red", "n1", "combined", target], cwd=self.root, env=self.env,
                   stdout=sp.DEVNULL, check=True, timeout=60)
        self.baseline = self.network()
        self.mounts = mount_table(Path("/proc/self/mountinfo").read_text())
        self.start()
        self.until(lambda: self.ready["server"] and self.reachable(), "first start")
        self.create(DEPLOYMENTS, "deployment.json")
        self.create(SERVICES, "service.json")
        self.marker = self.converged()
        assert (self.work/"claim/marker").read_text() == self.marker

    def run(self, interrupted):
        self.setup()
        self.flowing.set()
        traffic = [threading.Thread(target=self.loop, args=a, daemon=True) for a in
                   (("api", .05, self.probe_api), ("data", .25, self.probe_data),
                    ("write", self.p["write_interval"], self.write))]
        for t in traffic:
            t.start()
        due = {k: period/2 for k, period in self.p["every"].items()}
        cycle, sampled = 0, -math.inf
        while self.elapsed() < self.args.duration:
            assert not interrupted(), "interrupted"
            kind = CHURN[cycle % len(CHURN)]
            began = time.monotonic()
            detail = self.churn(kind)
            self.events[kind] = self.events.get(kind, 0) + 1
            cycle += 1
            if self.elapsed() - sampled >= self.p["sample_every"]:
                sampled = self.elapsed()
                self.emit("churn", event=kind, seconds=round(time.monotonic() - began, 3), **detail)
                self.sample()
                with self.locks["write"]:
                    self.check_wal()
            late = [k for k in due if self.elapsed() >= due[k]]
            for k in sorted(late, key=due.get):
                self.run_event(k)
                due[k] += self.p["every"][k]
            rest = time.monotonic() + self.p["interval"]
            while time.monotonic() < rest and not interrupted():
                self.healthy()
                time.sleep(.1)
        self.finish(traffic)

    def finish(self, traffic):
        self.sample()
        self.phase("churn", data_errors=True)
        last = self.identity()[0]
        self.api("DELETE", SERVICES + "/svc")
        self.api("DELETE", DEPLOYMENTS + "/demo")
        self.retired(last)
        self.clean_slot()
        self.stop.set()
        for t in traffic:
            t.join(timeout=20)
            assert not t.is_alive()
        for path in (DEPLOYMENTS, REPLICAS, PODS, SERVICES, SLICES):
            assert not self.items(path), path
        self.healthy()
        self.durable()
        self.group.stdin.close()
        assert self.group.wait(timeout=12) == 0
        self.reap()
        assert not self.processes() and self.network() == self.baseline
        self.clean_files()

    def report(self, error):
        now = self.elapsed()
        suspended = time.clock_gettime(time.CLOCK_BOOTTIME) - self.boot - now
        p = self.p
        return dict(elapsed_s=round(now, 3), suspended_s=round(suspended, 3), completed=error is None, error=error,
                    events=self.events, restart_max_s=round(self.restart_max, 3),
                    latency_ms={k: h.summary() for k, h in self.latency.items()}, slow=self.slow,
                    checks=self.checks, wal=dict(self.wal, acknowledged_revision=self.acked_rv),
                    plateau={k: plateau(v, p["warmup"], p["age_warmup"], p["min_life_samples"])
                             for k, v in self.series.items()},
                    peak_total_rss_kib=self.peak_total,
                    diagnostics=list(self.errors) if error else [])


def inner(args):
    if os.getpid() != 1 or os.readlink("/proc/self/ns/net") == args.host_net:
        raise RuntimeError("disposable namespaces required")
    assert socket.if_nameindex() == [(1, "lo")]
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    root = Path(args.state)
    # The shared issuer signs for one day. Cover the whole run without changing it.
    days, issue = str(math.ceil(args.duration / 86400) + 2), sp.run

    def longer(command, **kwargs):
        command = list(command)
        if "-days" in command:
            command[command.index("-days") + 1] = days
        return issue(command, **kwargs)
    with mock.patch.object(fixtures.subprocess, "run", longer):
        fixtures.provision(root)
    parent_gone = threading.Event()

    def parent():
        sys.stdin.buffer.read()
        parent_gone.set()
    threading.Thread(target=parent, daemon=True).start()
    node, error = Node(args, root), None
    try:
        node.run(parent_gone.is_set)
    except BaseException as caught:
        error = describe(caught)
    node.stop.set()
    if error and node.group:
        try:
            node.group.wait(timeout=1)
        except sp.TimeoutExpired:
            pass
        error += f"; supervisor exit {node.group.returncode}"
    result = node.report(error)
    node.emit("end", error=error)
    os.fsync(node.log.fileno())
    Path(args.result).write_text(json.dumps(result))
    # Exiting as PID 1 tears down anything a failed run left in the namespace.
    os._exit(0)


def filesystem(path):
    return sp.check_output(["stat", "-f", "-c", "%T", path], text=True).strip()


def outer(args):
    if not __debug__ or os.geteuid() == 0:
        raise SystemExit("ordinary user and assertions required")
    profile = PROFILES[args.profile]
    if args.duration and args.profile == "acceptance":
        raise SystemExit("acceptance duration is fixed at 72 hours")
    args.duration = args.duration or profile["duration"]
    source = Path(args.binary).resolve(strict=True)
    report = Path(args.report).absolute()
    progress = report.with_suffix(".jsonl")
    for path in (report, progress):
        if path.exists():
            raise SystemExit(f"refusing to overwrite {path}")
    fs = filesystem(args.state_dir)
    if args.profile == "acceptance" and fs in ("tmpfs", "ramfs", "overlay"):
        raise SystemExit(f"acceptance needs persistent storage, {args.state_dir} is {fs}")
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda *_: child.stdin.close() if child and not child.stdin.closed else None)
    child = None
    base = Path(tempfile.mkdtemp(prefix="bk-c11-", dir=args.state_dir))
    try:
        # Keep the candidate immutable for three days of restarts.
        binary, state, result = base/"bloodkube", base/"node", base/"result"
        shutil.copyfile(source, binary)
        binary.chmod(0o500)
        state.mkdir(mode=0o700)
        meta = dict(schema=SCHEMA, profile=args.profile, seed=args.seed, duration_s=args.duration,
                    started=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    binary=dict(sha256=digest(binary), bytes=binary.stat().st_size),
                    harness={p.name: digest(p) for p in (HERE/"endurance.py", HERE/"gate.py")},
                    host=dict(machine=platform.machine(), kernel=platform.release(), cpus=os.cpu_count(), load=os.getloadavg(),
                              state_fs=fs, python=platform.python_version()), limits=profile)
        child = sp.Popen(["unshare", "-Urnpf", "--mount-proc", "--kill-child", sys.executable, "-B", __file__,
                          "--inner", "--profile", args.profile, "--duration", str(args.duration),
                          "--seed", str(args.seed), "--binary", str(binary), "--state", str(state),
                          "--result", str(result), "--progress", str(progress),
                          "--host-net", os.readlink("/proc/self/ns/net")],
                         stdin=sp.PIPE, start_new_session=True)
        try:
            child.wait(timeout=args.duration + 600)
        except sp.TimeoutExpired:
            child.kill()
            child.wait()
        if result.exists():
            body = json.loads(result.read_text())
            full = meta | body
            full["failures"] = evaluate(full)
        else:
            full = meta | dict(completed=False, error=f"harness exited {child.returncode} without a result",
                               failures=["no result"])
        full["verdict"] = "fail" if full["failures"] else "pass"
        # Only a full, unmodified acceptance run can qualify C11.
        full["qualifies_72h"] = full["verdict"] == "pass" and args.profile == "acceptance"
        pending = report.with_suffix(".tmp")
        pending.write_text(json.dumps(full, indent=1) + "\n")
        os.replace(pending, report)
    finally:
        if args.keep:
            print("kept", base, file=sys.stderr)
        else:
            shutil.rmtree(base, ignore_errors=True)
    print(json.dumps({k: full.get(k) for k in ("verdict", "profile", "elapsed_s", "qualifies_72h", "failures")}))
    return full["verdict"] != "pass"


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--binary", required=True)
    args.add_argument("--profile", choices=PROFILES, default="smoke")
    args.add_argument("--duration", type=float, help="seconds, smoke only")
    args.add_argument("--report")
    args.add_argument("--state-dir", default="/var/tmp", help="parent directory on persistent storage")
    args.add_argument("--seed", type=int, default=11)
    args.add_argument("--keep", action="store_true", help="retain node state, including disposable keys")
    for hidden in ("--state", "--result", "--progress", "--host-net"):
        args.add_argument(hidden, help=argparse.SUPPRESS)
    args.add_argument("--inner", action="store_true", help=argparse.SUPPRESS)
    a = args.parse_args()
    if a.inner:
        return inner(a)
    if not a.report:
        args.error("--report is required")
    return outer(a)


if __name__ == "__main__":
    sys.exit(main())
