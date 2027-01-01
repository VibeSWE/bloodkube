"""Verify independent live-attempt ownership, attach SIGKILL survival, and resume."""
import argparse
import ctypes
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile
import time

if not __debug__:
    raise RuntimeError("assertions required")

READY_TIMEOUT = 45.0
STEP_TIMEOUT = 15.0
FINISH_TIMEOUT = 50.0
KILL_TIMEOUT = 5.0
GUARD_TIMEOUT = 10.0
PR_SET_CHILD_SUBREAPER = 36
STATE_FILES = ("identity", "snapshot", "pod.json", "pod.next", "reaped")


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


class LineReader:
    """Bounded line reader over an unbuffered pipe fd without polling."""

    def __init__(self, stream):
        self.fd = stream.fileno()
        self.buf = bytearray()

    def readline(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            nl = self.buf.find(b"\n")
            if nl != -1:
                line = bytes(self.buf[:nl + 1])
                del self.buf[:nl + 1]
                return line
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"timed out waiting for line; partial={bytes(self.buf)!r}")
            ready, _, _ = select.select([self.fd], [], [], remaining)
            if not ready:
                raise TimeoutError(f"timed out waiting for line; partial={bytes(self.buf)!r}")
            chunk = os.read(self.fd, 4096)
            if not chunk:
                if self.buf:
                    line = bytes(self.buf)
                    self.buf.clear()
                    return line
                return b""
            self.buf.extend(chunk)

    def has_pending(self):
        return bool(self.buf) or bool(select.select([self.fd], [], [], 0)[0])


def send_json_eof(proc, payload):
    view = memoryview(json.dumps(payload).encode())
    try:
        while view:
            written = proc.stdin.write(view)
            if not written:
                raise RuntimeError("short write to stdin")
            view = view[written:]
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        proc.stdin = None


def drain_nonblocking(stream):
    if stream is None or stream.closed:
        return b""
    fd = stream.fileno()
    chunks = []
    while select.select([fd], [], [], 0)[0]:
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def state_files(directory):
    return {p.name: (p.stat().st_ino, p.read_bytes()) for p in directory.iterdir()
            if p.name in STATE_FILES}


def read_probe_identity(pid, owner_pid, leaf, expected_cgroup):
    raw_stat = Path(f"/proc/{pid}/stat").read_text()
    lparen = raw_stat.find("(")
    rparen = raw_stat.rfind(")")
    require(lparen > 0 and rparen > lparen, f"malformed /proc/{pid}/stat: {raw_stat!r}")
    stat_pid = int(raw_stat[:lparen].strip())
    comm = raw_stat[lparen + 1:rparen]
    fields = raw_stat[rparen + 2:].split()
    require(len(fields) >= 20, f"short /proc/{pid}/stat: {raw_stat!r}")
    state = fields[0]
    ppid = int(fields[1])
    starttime = int(fields[19])
    require(stat_pid == pid, f"stat pid mismatch: {stat_pid} != {pid}")
    require(state in ("R", "S", "D"), f"probe {pid} not live: state={state}")
    require(ppid == owner_pid, f"probe {pid} parent {ppid} != owner {owner_pid}")

    status = {}
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            status[key] = value.strip()
    require(int(status["Pid"]) == pid, f"status Pid mismatch: {status.get('Pid')}")
    require(int(status["PPid"]) == owner_pid, f"status PPid mismatch: {status.get('PPid')}")
    nspid = tuple(status["NSpid"].split())
    require(nspid == (str(pid), "1"), f"unexpected probe NSpid: {nspid}")

    cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    require(cmdline == b"/probe\x00", f"unexpected probe cmdline: {cmdline!r}")

    probe_cgroup = Path(f"/proc/{pid}/cgroup").read_text().strip()
    owner_cgroup = Path(f"/proc/{owner_pid}/cgroup").read_text().strip()
    require(probe_cgroup == expected_cgroup,
            f"probe cgroup {probe_cgroup!r} != {expected_cgroup!r}")
    require(owner_cgroup != expected_cgroup,
            f"owner {owner_pid} unexpectedly in probe cgroup {owner_cgroup!r}")
    require((leaf / "cgroup.procs").read_text().split() == [str(pid)],
            f"unexpected leaf cgroup.procs: {(leaf / 'cgroup.procs').read_text()!r}")
    require((leaf / "pids.current").read_text().strip() == "1",
            f"unexpected leaf pids.current: {(leaf / 'pids.current').read_text()!r}")
    require((leaf / "pids.max").read_text().strip() == "1",
            f"unexpected leaf pids.max: {(leaf / 'pids.max').read_text()!r}")

    ns_pid = None
    try:
        ns_pid = os.readlink(f"/proc/{pid}/ns/pid")
    except PermissionError:
        pass
    return (pid, starttime, ppid, comm, nspid, cmdline, probe_cgroup, ns_pid)


def pod_lock_held(directory):
    # Blood locks this sidecar, because pod.json itself is replaced by rename.
    with (directory / ".pod.json.lock").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def set_subreaper(enabled):
    # Adopt the active owner when its guard dies, so its exit status is visible.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, ctypes.c_ulong(enabled), ctypes.c_ulong(0),
                  ctypes.c_ulong(0), ctypes.c_ulong(0)):
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER")


def only_child(pid):
    child, = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    return int(child)


def launch_loss(trial, host, manifest, env, data, leaf, expected_cgroup, attempt_row, guard, reader):
    """Kill the active owner after clone and budgeting, before the first gate byte."""
    line = reader.readline(READY_TIMEOUT)
    require(line == b"launched\n", f"expected launch barrier, got {line!r}")
    active = only_child(guard.pid)
    probe, = (int(pid) for pid in (leaf / "cgroup.procs").read_text().split())
    require(only_child(active) == probe, "probe is not the active owner's child")
    require(Path(f"/proc/{probe}/cgroup").read_text().strip() == expected_cgroup,
            "probe outside its leaf")
    # Still the host image, so it has not run close_range or exec.
    require(Path(f"/proc/{probe}/cmdline").read_bytes() ==
            Path(f"/proc/{active}/cmdline").read_bytes(), "probe already executed")
    before = state_files(data)
    pending = json.loads((data / "pod.json").read_text())
    require(set(before) == {"identity", "pod.json"} and pending["starting"] is True and
            pending["attempt"] == 1 and not pending["observed"],
            f"unexpected state at the launch barrier: {before}")
    require((data / "root" / "probe").exists(), "launcher files missing at the barrier")
    require(pod_lock_held(data), "Pod lock free before owner death")

    active_fd = os.pidfd_open(active)
    try:
        probe_fd = os.pidfd_open(probe)
        try:
            require(only_child(guard.pid) == active, "owner changed")
            signal.pidfd_send_signal(active_fd, signal.SIGKILL)
            require(guard.wait(timeout=GUARD_TIMEOUT) == 75, f"guard exit {guard.returncode}")
            require(select.select([active_fd], [], [], 0)[0], "owner survived SIGKILL")
            require(select.select([probe_fd], [], [], 0)[0], "probe outlived its guard")
        finally:
            os.close(probe_fd)
    finally:
        os.close(active_fd)

    def check_released(when):
        require(not (leaf / "cgroup.procs").read_text(), f"probe leaf occupied {when}")
        require((leaf / "pids.current").read_text().strip() == "0", f"PID charge remains {when}")
        require(not any((data / name).exists() for name in ("root", "owner.sock")),
                f"root or socket left behind {when}")
        require(state_files(data) == before, f"durable state changed {when}")
        require(not pod_lock_held(data), f"Pod lock still held {when}")

    check_released("after guard exit")
    require(not reader.buf and guard.stdout.read() == b"", "unexpected guard stdout")
    log = guard.stderr.read().decode(errors="replace")
    require(re.findall(r"anchor=(\d+) probe=(\d+) (\S+)", log) == [(str(active), str(probe), manifest)],
            f"expected a single launch:\n{log}")
    require(log.count(f"budget verified: pid={probe} pids.current=1 pids.max=1") == 1,
            f"missing single budget verification:\n{log}")
    require(f"standby={guard.pid} unresolved owner={active} reaped=1\n" in log and
            "stdout=" not in log and "adopted probe" not in log,
            f"guard did not reap one unreleased probe:\n{log}")

    retries = (("s3-v0", "red", "n1", "attempt"), ("s3-owner", "red", "n1"),
               ("s3-guard", "red", "n1"))
    for command in retries:
        denied = subprocess.run([host, *command], env=env, cwd=data, input=json.dumps(attempt_row),
                                text=True, capture_output=True, timeout=STEP_TIMEOUT)
        require(denied.returncode == 75 and not denied.stdout and "anchor=" not in denied.stderr,
                f"retry not refused: {denied}")
        check_released(f"after {command[0]} retry")
    print(f"launch-loss trial {trial}: SIGKILL owner={active} before first gate byte, "
          f"guard={guard.pid} exit=75 reaped probe={probe} lock=free leaf=empty", flush=True)
    return f"guard=75 reaped=1 refused={len(retries)} launches=1 lock=free leaf=empty"


def open_pidfd(pid):
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid, 0)
    return None


def cleanup_leaf(leaf):
    # Only the dedicated one-process test leaf may be cleaned. Never signal
    # a numeric PID from a possibly stale cgroup.procs listing.
    if (leaf / "cgroup.procs").read_text().strip():
        (leaf / "cgroup.kill").write_text("1")


def close_proc_streams(proc):
    if proc is None:
        return
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None and not stream.closed:
            stream.close()


def run_trial(mode, trial, host, manifest, env, leaf, expected_cgroup,
              resource_row, attempt_row, auth_row):
    require(not (leaf / "cgroup.procs").read_text(), "probe leaf not empty before trial")
    require((leaf / "pids.current").read_text().strip() == "0", "leaf pids.current != 0")

    with tempfile.TemporaryDirectory() as directory:
        data = Path(directory)

        def s3_v0(lane, row):
            before = state_files(data)
            r = subprocess.run([host, "s3-v0", "red", "n1", lane], env=env, cwd=data,
                               input=json.dumps(row), text=True, capture_output=True,
                               timeout=STEP_TIMEOUT)
            require(r.returncode == 0 and not r.stderr, f"s3-v0 {lane} failed: {r}")
            pack = json.loads(r.stdout)
            require(pack["version"] == 0 and len(pack["results"]) == 1, f"bad pack: {pack}")
            response, = pack["results"]
            if not response["effect"]:
                require(state_files(data) == before, f"s3-v0 {lane} mutated files")
            return response

        start = subprocess.run([host, "start", "red"], env=env, cwd=data, input=b"",
                               capture_output=True, timeout=STEP_TIMEOUT)
        require(start.returncode == 0 and (data / "identity").read_bytes() == b"red",
                f"start red failed: {start}")
        assigned = s3_v0("resource", resource_row)
        require(assigned == {"code": "ok", "value": "u1", "effect": "assign u1=n1@1",
                             "retry": "none"}, f"unexpected resource reply: {assigned}")

        owner = None
        attach = None
        resume = None
        pidfd = None
        orphan = None  # pidfd of the active owner once its guard is dead

        def owner_alive():
            if orphan is None:
                return owner.poll() is None
            return not select.select([orphan], [], [], 0)[0]

        try:
            role = {"direct": "s3-owner", "launch-loss": "s4-guard"}.get(mode, "s3-guard")
            owner = subprocess.Popen([host, role, "red", "n1"], env=env, cwd=data,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0)
            send_json_eof(owner, attempt_row)
            owner_reader = LineReader(owner.stdout)
            if mode == "launch-loss":
                return launch_loss(trial, host, manifest, env, data, leaf, expected_cgroup,
                                   attempt_row, owner, owner_reader)
            ready = owner_reader.readline(READY_TIMEOUT)
            require(ready == b"ready\n", f"expected ready\\n from s3-owner, got {ready!r}")
            require(owner.poll() is None, f"s3-owner exited after ready: {owner.returncode}")

            pending = json.loads((data / "pod.json").read_text())
            require(pending["starting"] is True and pending["uid"] == "u1" and
                    pending["assigned"] == "n1" and pending["attempt"] == 1 and
                    pending["attempt_revision"] == 1 and pending["observed"] == "",
                    f"unexpected pending pod.json: {pending}")

            leaf_procs = (leaf / "cgroup.procs").read_text().split()
            require(len(leaf_procs) == 1, f"expected 1 live probe in leaf, got {leaf_procs}")
            probe_pid = int(leaf_procs[0])
            require(probe_pid != owner.pid, "owner unexpectedly shares probe PID")
            pidfd = open_pidfd(probe_pid)
            active = owner.pid
            if mode != "direct":
                active = only_child(owner.pid)
            initial_identity = read_probe_identity(probe_pid, active, leaf, expected_cgroup)
            parent = active
            if pidfd is not None:
                require(not select.select([pidfd], [], [], 0)[0], "probe exited right after ready")

            running_line = f"u1/1|{probe_pid}|A|running\n".encode()
            terminal_line = f"u1/1|{probe_pid}|ABC|37\n".encode()

            attach = subprocess.Popen([host, "s3-attach", "red", "n1"], env=env, cwd=data,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)
            send_json_eof(attach, attempt_row)
            attach_reader = LineReader(attach.stdout)
            first_attach = attach_reader.readline(STEP_TIMEOUT)
            require(first_attach == running_line,
                    f"attach line mismatch: expected {running_line!r}, got {first_attach!r}")
            require(attach.poll() is None, f"s3-attach exited instead of blocking: {attach.returncode}")
            require(not attach_reader.has_pending(), "unexpected extra output from s3-attach")
            require(read_probe_identity(probe_pid, parent, leaf, expected_cgroup) == initial_identity,
                    "probe identity changed while attached")
            require(attach.poll() is None, "s3-attach exited before SIGKILL")

            attach.kill()
            attach.wait(timeout=KILL_TIMEOUT)
            require(attach.returncode == -signal.SIGKILL,
                    f"expected SIGKILL on s3-attach, got {attach.returncode}")
            require(not attach_reader.buf and attach.stdout.read() == b"",
                    "extra stdout from s3-attach after SIGKILL")
            attach_err = attach.stderr.read().decode(errors="replace")
            require("anchor=" not in attach_err, f"s3-attach launched probe: {attach_err}")
            close_proc_streams(attach)
            attach = None

            require(owner.poll() is None, f"s3-owner died after attach SIGKILL: {owner.returncode}")
            if pidfd is not None:
                require(not select.select([pidfd], [], [], 0)[0],
                        "probe exited after attach SIGKILL")
            after_kill = read_probe_identity(probe_pid, parent, leaf, expected_cgroup)
            require(after_kill == initial_identity,
                    f"probe identity changed after attach SIGKILL: {initial_identity} -> {after_kill}")

            if mode == "takeover":
                # Pin the exact direct child of our standby before injecting death.
                before = state_files(data)
                fd = os.pidfd_open(active)
                try:
                    require(only_child(owner.pid) == active, "owner changed")
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                    require(select.select([fd], [], [], KILL_TIMEOUT)[0], "owner survived SIGKILL")
                finally:
                    os.close(fd)
                require(owner_reader.readline(READY_TIMEOUT) == b"ready\n", "standby not ready")
                parent = owner.pid
                adopted = read_probe_identity(probe_pid, parent, leaf, expected_cgroup)
                require(adopted == (*initial_identity[:2], parent, *initial_identity[3:]),
                        "adopted a different probe")
                require(state_files(data) == before, "takeover rewrote pending state")
                require(pod_lock_held(data), "takeover lost the Pod lock")
                initial_identity = adopted
                print(f"SIGKILL owner={active} standby={parent} live probe={probe_pid} "
                      f"starttime={adopted[1]} unchanged", flush=True)

            if mode == "guard-loss":
                before = state_files(data)
                set_subreaper(True)
                orphan = os.pidfd_open(active)
                require(only_child(owner.pid) == active, "owner changed")
                owner.kill()
                require(owner.wait(timeout=KILL_TIMEOUT) == -signal.SIGKILL,
                        f"expected SIGKILL on guard, got {owner.returncode}")
                require(owner_alive(), "active owner died with its guard")
                status = Path(f"/proc/{active}/status").read_text()
                require(f"\nPPid:\t{os.getpid()}\n" in status, "active owner not reparented")
                require(read_probe_identity(probe_pid, active, leaf, expected_cgroup) ==
                        initial_identity, "probe identity changed after guard SIGKILL")
                require(state_files(data) == before, "guard death changed pending state")
                require(pod_lock_held(data), "guard death released the Pod lock")
                print(f"SIGKILL guard={owner.pid} live owner={active} probe={probe_pid} unchanged",
                      flush=True)

            mismatches = [
                ("s3-owner", "second-owner", "red", "n1", attempt_row),
                ("s3-attach", "cluster", "blue", "n1", attempt_row),
                ("s3-attach", "cli-node", "red", "n2", attempt_row),
                ("s3-attach", "body-node", "red", "n1", dict(attempt_row, node="n2")),
                ("s3-attach", "uid", "red", "n1", dict(attempt_row, uid="u2")),
                ("s3-attach", "attempt", "red", "n1", dict(attempt_row, attempt=2)),
                ("s3-attach", "revision", "red", "n1", dict(attempt_row, revision=2)),
                ("s3-attach", "op", "red", "n1", dict(attempt_row, op="exit")),
                ("s3-resume", "resume-attempt", "red", "n1", dict(attempt_row, attempt=2)),
                ("s3-resume", "resume-uid", "red", "n1", dict(attempt_row, uid="u2")),
            ]
            for role, label, cluster, node, row in mismatches:
                denied = subprocess.run([host, role, cluster, node], env=env, cwd=data,
                                        input=json.dumps(row), text=True, capture_output=True,
                                        timeout=STEP_TIMEOUT)
                require(denied.returncode == (65 if label == "cluster" else 75) and not denied.stdout and
                        "anchor=" not in denied.stderr,
                        f"expected denied {role} ({label}), got {denied}")

            require(owner_alive(), "s3-owner exited after denied attaches")
            if pidfd is not None:
                require(not select.select([pidfd], [], [], 0)[0],
                        "probe exited after denied attaches")
            require(read_probe_identity(probe_pid, parent, leaf, expected_cgroup) == initial_identity,
                    "probe identity changed after denied attaches")

            resume = subprocess.Popen([host, "s3-resume", "red", "n1"], env=env, cwd=data,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)
            send_json_eof(resume, attempt_row)
            resume_reader = LineReader(resume.stdout)
            line1 = resume_reader.readline(STEP_TIMEOUT)
            require(line1 == running_line,
                    f"resume line 1 mismatch: expected {running_line!r}, got {line1!r}")
            line2 = resume_reader.readline(FINISH_TIMEOUT)
            require(line2 == terminal_line,
                    f"resume line 2 mismatch: expected {terminal_line!r}, got {line2!r}")
            eof = resume_reader.readline(STEP_TIMEOUT)
            require(eof == b"", f"unexpected trailing stdout from s3-resume: {eof!r}")
            require(resume.wait(timeout=STEP_TIMEOUT) == 0,
                    f"s3-resume nonzero exit: {resume.returncode}")
            resume_err = resume.stderr.read().decode(errors="replace")
            require("anchor=" not in resume_err, f"s3-resume launched probe: {resume_err}")
            close_proc_streams(resume)
            resume = None

            if orphan is None:
                owner_rc = owner.wait(timeout=FINISH_TIMEOUT)
            else:
                require(select.select([orphan], [], [], FINISH_TIMEOUT)[0], "active owner hung")
                owner_rc = os.waitstatus_to_exitcode(os.waitpid(active, 0)[1])
                os.close(orphan)
                orphan = None
            require(owner_rc == 0, f"s3-owner nonzero exit: {owner_rc}")
            require(not pod_lock_held(data), "Pod lock still held after terminal completion")
            require(not owner_reader.buf and owner.stdout.read() == b"",
                    "unexpected extra stdout from s3-owner")
            owner_err = owner.stderr.read().decode(errors="replace")
            close_proc_streams(owner)
            owner = None

            if pidfd is not None:
                require(bool(select.select([pidfd], [], [], 0)[0]),
                        "probe pidfd still live after owner exit")
                os.close(pidfd)
                pidfd = None

            anchors = re.findall(r"anchor=(\d+) probe=(\d+) " + re.escape(manifest), owner_err)
            all_anchors = re.findall(r"anchor=\d+ probe=\d+", owner_err)
            require(len(anchors) == 1 and len(all_anchors) == 1,
                    f"expected single launch for {manifest}, got {all_anchors}; stderr:\n{owner_err}")
            anchor_pid, launched_pid = (int(x) for x in anchors[0])
            require(anchor_pid == active and launched_pid == probe_pid,
                    f"anchor/probe mismatch: {(anchor_pid, launched_pid)} vs {(active, probe_pid)}")
            require(owner_err.count(f"budget verified: pid={probe_pid} pids.current=1 pids.max=1") == 1,
                    f"missing single budget verification:\n{owner_err}")
            require(owner_err.count(f"reaped probe={probe_pid} status=37") == 1,
                    f"missing single probe reap:\n{owner_err}")
            for marker in (f"probe={probe_pid} stdout=A", f"probe={probe_pid} stdout=B",
                           f"probe={probe_pid} stdout=C", "reaped SIGKILL", "reply=stale"):
                require(marker in owner_err, f"missing {marker!r} in owner stderr:\n{owner_err}")

            record = f"u1/1|{probe_pid}|ABC|37"
            require(not any((data / name).exists() for name in ("pod.next", "root", "owner.sock")),
                    "staged state, root or socket left behind")
            require((data / "snapshot").read_text() == record,
                    f"snapshot mismatch: {(data / 'snapshot').read_text()!r}")
            require((data / "reaped").exists() and
                    (data / "reaped").read_bytes() == (data / "pod.json").read_bytes(),
                    "reaped receipt missing or differs from durable pod.json")
            saved = json.loads((data / "pod.json").read_text())
            require(saved["starting"] is False and saved["observed"] == record and
                    saved["uid"] == "u1" and saved["assigned"] == "n1" and
                    saved["attempt"] == 1 and saved["attempt_revision"] == 1,
                    f"unexpected terminal pod.json: {saved}")

            observed = s3_v0("observed", auth_row)
            require(observed == {"code": "ok", "value": record, "effect": "", "retry": "none"},
                    f"unexpected observed reply: {observed}")
            duplicate = s3_v0("attempt", attempt_row)
            require(duplicate == {"code": "duplicate", "value": "u1/1", "effect": "", "retry": "none"},
                    f"unexpected duplicate reply: {duplicate}")

            before_post = state_files(data)
            post_attach = subprocess.run([host, "s3-attach", "red", "n1"], env=env, cwd=data,
                                         input=json.dumps(attempt_row), text=True,
                                         capture_output=True, timeout=STEP_TIMEOUT)
            require(post_attach.returncode == 75 and not post_attach.stdout and
                    state_files(data) == before_post,
                    f"post-terminal s3-attach not denied cleanly: {post_attach}")

            require(not (leaf / "cgroup.procs").read_text(), "probe leaf still occupied")
            require((leaf / "pids.current").read_text().strip() == "0", "leaf pids.current != 0")

            print(
                f"owner {mode} trial {trial}: owner={parent} probe={probe_pid} "
                f"attach=SIGKILL denied={len(mismatches)} resume=ABC/37 launches=1 leaf=empty",
                flush=True,
            )
            return f"denied={len(mismatches)} resume=ABC/37 observed=ok duplicate=u1/1 launches=1 leaf=empty"
        except BaseException:
            diag = []
            for name, proc in (("attach", attach), ("resume", resume), ("owner", owner)):
                if proc is None:
                    continue
                err = drain_nonblocking(proc.stderr).decode(errors="replace").strip()
                if proc.poll() is None:
                    proc.kill()
                    try:
                        proc.wait(timeout=KILL_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        pass
                err2 = drain_nonblocking(proc.stderr).decode(errors="replace").strip()
                combined = "\n".join(part for part in (err, err2) if part)
                diag.append(f"{name}(rc={proc.returncode}): {combined or '<no stderr>'}")
            cleanup_leaf(leaf)
            if diag:
                print("ownerprobe failure diagnostics:\n" + "\n".join(diag),
                      file=sys.stderr, flush=True)
            raise
        finally:
            if pidfd is not None:
                os.close(pidfd)
            if orphan is not None:
                try:
                    signal.pidfd_send_signal(orphan, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if select.select([orphan], [], [], KILL_TIMEOUT)[0]:
                    try:
                        os.waitpid(active, 0)
                    except ChildProcessError:
                        pass
                os.close(orphan)
            if mode == "guard-loss":
                set_subreaper(False)
            for proc in (attach, resume, owner):
                if proc is not None:
                    if proc.poll() is None:
                        proc.kill()
                        try:
                            proc.wait(timeout=KILL_TIMEOUT)
                        except subprocess.TimeoutExpired:
                            pass
                    close_proc_streams(proc)
            cleanup_leaf(leaf)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("host", type=Path)
    parser.add_argument("--manifest", required=True)
    args = parser.parse_args()
    host = args.host.resolve(strict=True)
    leaf_raw = os.environ.get("S2_TEST_LEAF")
    require(leaf_raw, "S2_TEST_LEAF must be set")
    leaf = Path(leaf_raw)
    runner = Path("/proc/self/cgroup").read_text().strip()
    require(re.fullmatch(r"0::/.*/bloodkube-s2-[0-9a-f]{32}\.scope/runner", runner),
            "expected a private budget.py scope")
    require(leaf.resolve() == Path("/sys/fs/cgroup", runner[4:]).parent / "probe",
            "refusing an unrelated cgroup")
    expected_cgroup = "0::/" + leaf.resolve().relative_to(Path("/sys/fs/cgroup").resolve()).as_posix()

    fixtures = Path(__file__).resolve().parent.parent / "s3" / "inputs"
    resource_row = json.loads((fixtures / "resource.json").read_text())[0]
    attempt_row = json.loads((fixtures / "attempt.json").read_text())[0]
    auth_row = json.loads((fixtures / "auth.json").read_text())[0]
    env = {"HOME": "/absent", "PATH": "/absent", "S2_TEST_LEAF": str(leaf)}

    os.umask(0o077)
    for mode in ("direct", "guarded", "takeover", "guard-loss", "launch-loss"):
        outcomes = [
            run_trial(mode, trial, host, args.manifest, env, leaf, expected_cgroup,
                      resource_row, attempt_row, auth_row)
            for trial in (1, 2)
        ]
        require(outcomes[0] == outcomes[1], f"trial outcomes diverged: {outcomes}")
        print("ownerprobe twice:", mode, outcomes[0], flush=True)


if __name__ == "__main__":
    main()
