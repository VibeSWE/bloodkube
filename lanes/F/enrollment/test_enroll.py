"""Exercise enrollment with disposable issuers, keys and directories only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import fcntl
import io
import json
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import enroll

HERE = Path(__file__).parent
BK = os.environ.get("BK")
LOADER = os.environ.get("BK_LOADER")
ARCH = "arm64" if os.uname().machine == "aarch64" else "amd64"
# Kill this process immediately before its Nth change to the filesystem, or
# report how many changes a complete run makes when N is 0.
CUT = """
import os, signal, subprocess, sys, tempfile
import enroll
limit, seen, tempfile.tempdir = int(sys.argv[1]), 0, sys.argv[2]
def cut(real, applies=lambda a: True):
    def call(*args, **kwargs):
        global seen
        if applies(args):
            seen += 1
            if seen == limit:
                os.kill(os.getpid(), signal.SIGKILL)
        return real(*args, **kwargs)
    return call
for name in ("mkdir", "symlink", "replace", "fsync", "unlink", "rmdir"):
    setattr(os, name, cut(getattr(os, name)))
subprocess.run = cut(subprocess.run, lambda a: a[0][1] in ("genpkey", "req"))
code = enroll.main(sys.argv[3:])
print(seen)
sys.exit(code)
"""


def resign(pem, issuer, start, end):
    """Give a certificate another validity period. Needs OpenSSL 3.4 or later."""
    signer = ["-signkey", issuer/"ca.key"] if pem.name == "ca.pem" else \
        ["-CA", issuer/"ca.pem", "-CAkey", issuer/"ca.key"]
    now = datetime.now(timezone.utc)
    dates = [(now + timedelta(seconds=s)).strftime("%Y%m%d%H%M%SZ") for s in (start, end)]
    subprocess.run(["openssl", "x509", "-in", pem, *signer, "-not_before", dates[0], "-not_after", dates[1],
                    "-copy_extensions", "copyall", "-out", pem], check=True, capture_output=True)


def snapshot(root):
    return {str(p.relative_to(root)): os.readlink(p) if p.is_symlink() else
            p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.issuer = self.tmp/"issuer"
        self.cli("init-ca", self.issuer, "red")
        self.root = self.node()

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = enroll.main([str(a) for a in args])
            except SystemExit as e:
                rc = e.code
        self.assertEqual(rc, code, (args, out.getvalue(), err.getvalue()))
        self.assertNotIn("PRIVATE KEY", out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def fingerprint(self, issuer):
        return enroll.fingerprint(issuer/"ca.pem")

    def replacement(self, name="new", cluster="red"):
        """Create another issuer and return the arguments that select it."""
        issuer = self.tmp/name
        said = self.cli("init-ca", issuer, cluster)
        self.assertIn(f"issuer sha256 {self.fingerprint(issuer)}\n", said)
        return issuer, "--sha256", self.fingerprint(issuer)

    def expire_issuer(self, root):
        """Expire the issuer and the copy a node installed from it."""
        resign(self.issuer/"ca.pem", self.issuer, -7200, -3600)
        shutil.copyfile(self.issuer/"ca.pem", (root/"ca.pem").resolve())

    def node(self, name="node", role="combined", cluster="red", node="n1"):
        root = self.tmp/name
        root.mkdir(mode=0o700)
        for file in ("intent", "identity"):
            (root/file).write_text(f"v0 {cluster} {node} {role} linux/{ARCH} 0.0.28")
        return root

    def refused(self, root, *args, code):
        before = snapshot(root)
        message = self.cli(*args, code=code)
        self.assertEqual(before, snapshot(root))
        return message


class Enrollment(Case):
    def test_roles_receive_only_their_credentials(self):
        for role, names in enroll.SERVICES.items():
            root = self.node(role, role)
            self.cli("enroll", self.issuer, root)
            self.assertEqual({p.name for p in root.iterdir() if p.is_symlink()}, set(enroll.files(names)))
            self.cli("check", root)
            files = [p for p in (root/"credentials").rglob("*") if p.is_file() and not p.is_symlink()]
            self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in files))
            secret = (self.issuer/"ca.key").read_bytes()
            self.assertTrue(all(p.read_bytes() != secret for p in files))

    def test_renewal_rotates_keys_and_keeps_trust(self):
        self.cli("enroll", self.issuer, self.root)
        before = {p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        self.cli("renew", self.issuer, self.root)
        after = {p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        self.assertEqual({n for n in before if before[n] == after[n]}, {"ca.pem", "intent", "identity"})
        self.assertEqual(len(list((self.root/"credentials").iterdir())), 2)
        self.cli("check", self.root)

    def test_wrong_command_or_issuer_preserves_state(self):
        self.refused(self.root, "renew", self.issuer, self.root, code=65)
        self.cli("enroll", self.issuer, self.root)
        self.refused(self.root, "enroll", self.issuer, self.root, code=65)
        for name, cluster in (("blue", "blue"), ("other", "red")):
            self.cli("init-ca", self.tmp/name, cluster)
            self.refused(self.root, "renew", self.tmp/name, self.root, code=65)

    def test_incomplete_or_foreign_identity(self):
        record = (self.root/"identity").read_text()
        for bad in (None, "torn", record.replace("n1", "n2"), record + "\n"):
            (self.root/"identity").unlink(missing_ok=True)
            if bad is not None:
                (self.root/"identity").write_text(bad)
            self.refused(self.root, "enroll", self.issuer, self.root, code=65)
        for i, args in enumerate((dict(cluster="blue"), dict(node="n" * 53), dict(node="../x"))):
            root = self.node(f"bad{i}", **args)
            self.refused(root, "enroll", self.issuer, root, code=65)
        root = self.node("longest", "worker", node="n" * 52)
        self.cli("enroll", self.issuer, root)

    def test_unmanaged_credentials_are_never_replaced(self):
        for name in ("ca.pem", "server.key", "admin.pem"):
            (self.root/name).write_text("existing")
            self.refused(self.root, "enroll", self.issuer, self.root, code=65)
            (self.root/name).unlink()
        (self.root/"worker.key").symlink_to(self.issuer/"ca.key")
        self.refused(self.root, "enroll", self.issuer, self.root, code=65)

    def test_private_directories_and_issuer_key(self):
        self.root.chmod(0o750)
        self.refused(self.root, "enroll", self.issuer, self.root, code=75)
        self.root.chmod(0o700)
        link = self.tmp/"link"
        link.symlink_to(self.root)
        self.refused(self.root, "enroll", self.issuer, link, code=75)
        key = self.issuer/"ca.key"
        key.chmod(0o640)
        self.refused(self.root, "enroll", self.issuer, self.root, code=77)
        key.chmod(0o600)
        subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt",
                        "ec_paramgen_curve:P-256", "-out", key], check=True, capture_output=True)
        self.refused(self.root, "enroll", self.issuer, self.root, code=77)
        nested = self.root/"issuer"
        shutil.copytree(self.issuer, nested)
        self.refused(self.root, "enroll", nested, self.root, code=65)

    def test_lock_excludes_running_node(self):
        self.cli("enroll", self.issuer, self.root)
        fd = os.open(self.root, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH)
        self.refused(self.root, "renew", self.issuer, self.root, code=75)
        self.cli("check", self.root)

    def test_lifetimes(self):
        self.cli("init-ca", self.tmp/"short", "red", "--days", 2)
        self.refused(self.root, "enroll", self.tmp/"short", self.root, "--days", 3, code=77)
        self.refused(self.root, "enroll", self.issuer, self.root, "--days", 0, code=64)
        self.cli("enroll", self.issuer, self.root, "--days", 1)
        self.cli("check", self.root)
        self.refused(self.root, "check", self.root, "--within", 2, code=77)

    def test_expired_leaf_can_be_renewed(self):
        self.cli("enroll", self.issuer, self.root)
        pem = (self.root/"worker.pem").resolve()
        subprocess.run(["openssl", "x509", "-in", pem, "-CA", self.issuer/"ca.pem", "-CAkey",
                        self.issuer/"ca.key", "-not_before", "20200101000000Z", "-not_after",
                        "20200102000000Z", "-copy_extensions", "copyall", "-out", pem],
                       check=True, capture_output=True)
        self.assertIn("expired", self.refused(self.root, "check", self.root, code=77))
        self.cli("renew", self.issuer, self.root)
        self.cli("check", self.root)

    def test_check_rejects_substitution_and_trust_bundle(self):
        self.cli("enroll", self.issuer, self.root)
        current = (self.root/"ca.pem").resolve().parent
        saved = {p.name: p.read_bytes() for p in current.iterdir()}
        changes = [{"server.key": saved["worker.key"]},
                   {"server.key": saved["worker.key"], "server.pem": saved["worker.pem"]},
                   {"ca.pem": saved["ca.pem"] * 2}]
        for change in changes:
            for name, data in {**saved, **change}.items():
                (current/name).write_bytes(data)
            self.refused(self.root, "check", self.root, code=77)

    def test_existing_issuer_is_never_replaced(self):
        self.refused(self.issuer, "init-ca", self.issuer, "red", code=65)
        self.cli("init-ca", self.tmp/"new", "Red", code=64)
        self.assertFalse((self.tmp/"new").exists())

    def test_admin_has_a_separate_directory(self):
        self.refused(self.root, "enroll", self.issuer, self.root, "--admin", code=65)
        admin = self.tmp/"admin"
        admin.mkdir(mode=0o700)
        self.cli("enroll", self.issuer, admin, "--admin")
        self.cli("renew", self.issuer, admin, "--admin")
        self.cli("check", admin, "--admin")
        self.assertEqual({p.name for p in admin.iterdir()},
                         {"ca.pem", "admin.pem", "admin.key", "credentials"})
        if LOADER:
            loader = [LOADER, "2", "red", ""]
            self.assertEqual(subprocess.run(loader, cwd=admin, timeout=10).returncode, 0)
            loader[2] = "blue"
            self.assertEqual(subprocess.run(loader, cwd=admin, timeout=10).returncode, 1)


class Recovery(Case):
    def test_expired_issuer_is_replaced(self):
        self.cli("enroll", self.issuer, self.root)
        self.expire_issuer(self.root)
        for command in ("check", "renew"):
            args = (self.root,) if command == "check" else (self.issuer, self.root)
            self.assertIn("expired", self.refused(self.root, command, *args, code=77))
        # The expired issuer itself can never be selected.
        self.refused(self.root, "replace-ca", self.issuer, self.root,
                     "--sha256", self.fingerprint(self.issuer), code=77)
        new, *confirm = self.replacement()
        self.cli("replace-ca", new, self.root, *confirm)
        self.assertIn(confirm[1], self.cli("check", self.root))
        self.assertEqual(len(list((self.root/"credentials").iterdir())), 2)
        self.cli("renew", new, self.root)

    def test_lost_issuer_is_replaced_and_a_backup_still_renews(self):
        self.cli("enroll", self.issuer, self.root)
        backup = self.tmp/"backup"
        shutil.copytree(self.issuer, backup)
        shutil.rmtree(self.issuer)
        self.refused(self.root, "renew", self.issuer, self.root, code=75)
        self.cli("renew", backup, self.root)
        new, *confirm = self.replacement()
        self.cli("replace-ca", new, self.root, *confirm)
        self.refused(self.root, "renew", backup, self.root, code=65)
        # Repeating a completed replacement, as after a lost result, is safe.
        self.cli("replace-ca", new, self.root, *confirm)
        self.cli("check", self.root)

    def test_replacement_needs_the_confirmed_issuer(self):
        new, *confirm = self.replacement()
        self.refused(self.root, "replace-ca", new, self.root, *confirm, code=65)
        self.cli("enroll", self.issuer, self.root)
        self.refused(self.root, "replace-ca", new, self.root, code=64)
        self.refused(self.root, "replace-ca", new, self.root, "--sha256", "00", code=64)
        self.assertIn("--sha256", self.refused(self.root, "replace-ca", new, self.root, "--sha256",
                                               self.fingerprint(self.issuer), code=65))
        blue, *other = self.replacement("blue", "blue")
        self.refused(self.root, "replace-ca", blue, self.root, *other, code=65)
        fd = os.open(self.root, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_SH)
        self.refused(self.root, "replace-ca", new, self.root, *confirm, code=75)
        os.close(fd)
        spaced = ":".join(confirm[1][i:i+2] for i in range(0, 64, 2)).upper()
        self.cli("replace-ca", new, self.root, "--sha256", spaced)

    def test_admin_moves_to_the_same_cluster_only(self):
        admin = self.tmp/"admin"
        admin.mkdir(mode=0o700)
        self.cli("enroll", self.issuer, admin, "--admin")
        self.expire_issuer(admin)
        blue, *other = self.replacement("blue", "blue")
        self.refused(admin, "replace-ca", blue, admin, "--admin", *other, code=65)
        new, *confirm = self.replacement()
        self.cli("replace-ca", new, admin, "--admin", *confirm)
        self.cli("check", admin, "--admin")
        if LOADER:
            self.assertEqual(subprocess.run([LOADER, "2", "red", ""], cwd=admin, timeout=10).returncode, 0)

    def test_kill_before_every_change(self):
        """SIGKILL at each step leaves one complete set that F accepts, then retry succeeds."""
        env = {**os.environ, "PYTHONPATH": str(HERE), "PYTHONDONTWRITEBYTECODE": "1"}
        enrolled = self.node("enrolled")
        self.cli("enroll", self.issuer, enrolled)
        new, *confirm = self.replacement()

        def run(limit, scratch, root, command):
            issuer, extra = (new, confirm) if command == "replace-ca" else (self.issuer, ())
            return subprocess.run([sys.executable, "-B", "-c", CUT, str(limit), scratch, command, issuer,
                                   root, *extra], env=env, capture_output=True, text=True, timeout=60)

        def state(root):
            check = subprocess.run([sys.executable, "-B", HERE/"enroll.py", "check", root],
                                   env=env, capture_output=True, text=True, timeout=60)
            doctor = subprocess.run([BK, "doctor"], cwd=root, capture_output=True, timeout=10).returncode \
                if BK else None
            return check.returncode, doctor

        def trial(job):
            command, limit, clean = job
            scratch = Path(tempfile.mkdtemp(dir=self.tmp))
            root = scratch/"node"
            shutil.copytree(clean, root, symlinks=True)
            killed = run(limit, scratch, root, command)
            self.assertEqual(killed.returncode, -9, (job, killed.stderr))
            code, doctor = state(root)
            names = enroll.files(enroll.SERVICES["combined"])
            if code:
                # Only a first enrollment may have nothing installed.
                self.assertEqual((command, code, doctor), ("enroll", 65, 77 if BK else None), job)
                changed = False
            else:
                self.assertEqual(doctor, 0 if BK else None, job)
                old = [(clean/n).read_bytes() if (clean/n).exists() else None for n in names]
                differs = [(root/n).read_bytes() != o for n, o in zip(names, old)]
                changed = any(differs)
                # Renewal keeps ca.pem. Everything else changes together.
                self.assertEqual(differs, [changed and command != "renew"] + [changed]*4, job)
            retry = "renew" if command == "enroll" and not code else command
            again = run(0, scratch, root, retry)
            self.assertEqual(again.returncode, 0, (job, again.stderr))
            self.assertEqual(state(root), (0, 0 if BK else None), job)
            self.assertEqual(len(list((root/"credentials").iterdir())), 2, job)
            return changed

        jobs = []
        for command, clean in (("enroll", self.root), ("renew", enrolled), ("replace-ca", enrolled)):
            scratch = Path(tempfile.mkdtemp(dir=self.tmp))
            shutil.copytree(clean, scratch/"node", symlinks=True)
            total = run(0, scratch, scratch/"node", command)
            self.assertEqual(total.returncode, 0, total.stderr)
            steps = int(total.stdout.splitlines()[-1])
            self.assertGreater(steps, 12)
            jobs += [(command, n, clean) for n in range(1, steps + 1)]
        with ThreadPoolExecutor(min(6, os.cpu_count() or 1)) as pool:
            outcomes = list(pool.map(trial, jobs))
        for command in ("enroll", "renew", "replace-ca"):
            seen = [changed for job, changed in zip(jobs, outcomes) if job[0] == command]
            # One commit point, with cuts tested on both sides of it.
            self.assertEqual(seen, sorted(seen), command)
            self.assertEqual(set(seen), {False, True}, command)


class Failures(Case):
    def test_failure_at_every_openssl_call(self):
        """Fail each provider invocation in turn for first and later issuance."""
        real = enroll.openssl
        for command in ("enroll", "renew"):
            before, n = snapshot(self.root), 0
            while True:
                calls = 0

                def broken(*args, what):
                    nonlocal calls
                    calls += 1
                    if calls == n + 1:
                        raise enroll.Failure(enroll.PROVIDER, "injected")
                    return real(*args, what=what)
                with mock.patch.object(enroll, "openssl", broken), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc = enroll.main([command, str(self.issuer), str(self.root)])
                if rc == 0:
                    break
                self.assertIn(rc, (70, 77))
                self.assertEqual(before, snapshot(self.root), (command, n))
                n += 1
            self.assertGreater(n, 15)
            self.cli("check", self.root)

    def test_filesystem_failure_before_commit(self):
        for command in ("enroll", "renew"):
            for name in ("fsync", "symlink", "replace"):
                before = snapshot(self.root)
                with mock.patch.object(enroll.os, name, side_effect=OSError(28, "No space left")):
                    self.cli(command, self.issuer, self.root, code=70)
                self.assertEqual(before, snapshot(self.root), (command, name))
            self.cli(command, self.issuer, self.root)

    def test_unconfirmed_commit_keeps_both_generations(self):
        self.cli("enroll", self.issuer, self.root)
        old, real = (self.root/"ca.pem").resolve().parent, enroll.sync

        def broken(path):
            if Path(path).name == "credentials":
                raise OSError(5, "I/O error")
            real(path)
        with mock.patch.object(enroll, "sync", broken):
            self.assertIn("unconfirmed", self.cli("renew", self.issuer, self.root, code=70))
        self.assertTrue(old.is_dir())
        self.assertNotEqual(old, (self.root/"ca.pem").resolve().parent)
        self.cli("check", self.root)
        # The old set may still be the durable one. Keep it until that is settled.
        with mock.patch.object(enroll, "sync", broken):
            self.refused(self.root, "renew", self.issuer, self.root, code=70)
        self.assertTrue(old.is_dir())
        self.cli("renew", self.issuer, self.root)
        self.assertFalse(old.exists())

    def test_kill_around_commit(self):
        """Abrupt exit leaves the old or new complete generation, then retry succeeds."""
        script = ("import os, sys, enroll\n"
                  "real = os.replace\n"
                  "def cut(a, b):\n"
                  "    if sys.argv[1] == 'after': real(a, b)\n"
                  "    os._exit(9)\n"
                  "os.replace = cut\n"
                  "enroll.main(sys.argv[2:])\n")

        def cut(when, command):
            p = subprocess.run([sys.executable, "-B", "-c", script, when, command, self.issuer, self.root],
                               env={**os.environ, "PYTHONPATH": str(HERE)}, timeout=60)
            self.assertEqual(p.returncode, 9)
        cut("before", "enroll")
        self.cli("check", self.root, code=65)
        self.cli("enroll", self.issuer, self.root)
        for when in ("before", "after"):
            old = (self.root/"server.pem").read_bytes()
            cut(when, "renew")
            self.cli("check", self.root)
            self.assertEqual(old == (self.root/"server.pem").read_bytes(), when == "before")
            self.cli("renew", self.issuer, self.root)
            self.assertEqual(len(list((self.root/"credentials").iterdir())), 2)


@unittest.skipUnless(BK, "set BK to a built lane F binary, or use run.sh")
class Runtime(Case):
    def bk(self, *args, code=0):
        p = subprocess.run([BK, *args], cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, code, (args, p))
        return p.stdout

    @contextmanager
    def running(self, code=0):
        p = subprocess.Popen([BK, "start"], cwd=self.root, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, bufsize=0)
        try:
            port, self.supervisor, self.pids = 0, p, {}
            for role in ("server", "worker"):
                self.assertTrue(select.select([p.stdout], [], [], 10)[0], "readiness timeout")
                line = p.stdout.readline().decode().split()
                self.assertEqual(line[:2], ["ready", role])
                port, self.pids[role] = port or int(line[3]), int(line[2])
            yield port
            p.stdin.close()
            self.assertEqual(p.wait(10), code)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdin.close()
            p.stdout.close()

    def serial(self, port, credentials=None, verify=True):
        ctx = ssl.create_default_context(cafile=self.root/"ca.pem")
        if not verify:
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        credentials = credentials or self.root
        ctx.load_cert_chain(credentials/"worker.pem", credentials/"worker.key")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            with ctx.wrap_socket(raw, server_hostname="red.bk.test") as client:
                client.sendall(b"GET / HTTP/1.1\r\n\r\n")
                self.assertTrue(client.recv(100).startswith(b"HTTP/1.1 403"))
                return client.getpeercert().get("serialNumber")

    def saved(self, name):
        """Copy the installed credentials out of the node directory."""
        return Path(shutil.copytree((self.root/"ca.pem").resolve().parent, self.tmp/name))

    def rejected(self, port, **kwargs):
        # A TLS 1.3 server refuses the client after the client's handshake
        # completes, so this can surface as an alert, a reset or a broken pipe.
        with self.assertRaises((ssl.SSLError, ConnectionResetError, BrokenPipeError)) as caught:
            self.serial(port, **kwargs)
        return str(caught.exception)

    def test_expiry_while_running_then_renewal(self):
        self.cli("enroll", self.issuer, self.root)
        valid = self.saved("valid")
        expiry = time.time() + 12
        for name in ("server", "worker"):
            resign((self.root/f"{name}.pem").resolve(), self.issuer, -60, 12)
        with self.running(code=70) as port:
            self.serial(port)
            self.assertLess(time.time(), expiry, "too slow to observe the valid period")
            time.sleep(max(0, expiry + 1.5 - time.time()))
            # F refuses the expired client and clients refuse the expired server.
            self.rejected(port, verify=False)
            self.assertIn("expired", self.rejected(port, credentials=valid))
            self.serial(port, credentials=valid, verify=False)
            self.bk("doctor", code=77)
            self.refused(self.root, "renew", self.issuer, self.root, code=75)
            # A requested restart fails its preflight and keeps the old process.
            self.supervisor.stdin.write(b"w")
            self.assertFalse(select.select([self.supervisor.stdout], [], [], 1)[0])
            os.kill(self.pids["worker"], 0)
            # An unexpected exit cannot be recovered, so the whole node stops.
            os.kill(self.pids["worker"], signal.SIGKILL)
            self.assertEqual(self.supervisor.wait(20), 70)
        self.bk("start", code=77)
        self.cli("renew", self.issuer, self.root)
        self.bk("doctor")
        with self.running() as port:
            self.serial(port)

    def test_expired_issuer_then_replacement(self):
        self.cli("enroll", self.issuer, self.root)
        self.expire_issuer(self.root)
        for command in ("doctor", "start"):
            self.bk(command, code=77)
        self.refused(self.root, "renew", self.issuer, self.root, code=77)
        new, *confirm = self.replacement()
        self.cli("replace-ca", new, self.root, *confirm)
        self.bk("doctor")
        with self.running() as port:
            self.serial(port)

    def test_replaced_issuer_is_no_longer_trusted(self):
        self.cli("enroll", self.issuer, self.root)
        old = self.saved("old")
        with self.running() as port:
            self.serial(port, credentials=old)
        new, *confirm = self.replacement()
        self.cli("replace-ca", new, self.root, *confirm)
        with self.running() as port:
            self.serial(port)
            # Unexpired credentials from the old issuer fail in both directions.
            self.rejected(port, credentials=old, verify=False)
            self.assertEqual(self.bk("doctor").count("running"), 2)
            self.serial(port)

    def test_enroll_serve_drain_renew_serve(self):
        for name in ("intent", "identity"):
            (self.root/name).unlink()
        self.bk("apply", "red", "n1", "combined", f"linux/{ARCH}")
        self.bk("doctor", code=77)
        self.cli("enroll", self.issuer, self.root)
        (self.root/"assignment").write_text("ns/p u1 n1")
        serials = []
        for renewal in (False, True):
            if renewal:
                self.cli("renew", self.issuer, self.root)
            self.assertIn("credentials ok", self.bk("doctor"))
            with self.running() as port:
                pod = json.loads(self.bk("kubectl", "get", "pod", "ns/p", str(port)))
                self.assertEqual(pod["metadata"]["uid"], "u1")
                serials.append(self.serial(port))
                self.refused(self.root, "renew", self.issuer, self.root, code=75)
                self.assertEqual(self.serial(port), serials[-1])
        self.assertNotEqual(*serials)
        self.assertEqual(self.bk("apply", "red", "n1", "combined", f"linux/{ARCH}"), "duplicate red\n")


if __name__ == "__main__":
    unittest.main()
