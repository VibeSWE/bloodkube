"""Exercise enrollment with disposable issuers, keys and directories only."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import fcntl
import io
import json
import os
from pathlib import Path
import select
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import enroll

HERE = Path(__file__).parent
BK = os.environ.get("BK")
LOADER = os.environ.get("BK_LOADER")
ARCH = "arm64" if os.uname().machine == "aarch64" else "amd64"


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
    def running(self):
        p = subprocess.Popen([BK, "start"], cwd=self.root, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, bufsize=0)
        try:
            port = 0
            for role in ("server", "worker"):
                self.assertTrue(select.select([p.stdout], [], [], 10)[0], "readiness timeout")
                line = p.stdout.readline().decode().split()
                self.assertEqual(line[:2], ["ready", role])
                port = port or int(line[3])
            yield port
            p.stdin.close()
            self.assertEqual(p.wait(10), 0)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdin.close()
            p.stdout.close()

    def serial(self, port):
        ctx = ssl.create_default_context(cafile=self.root/"ca.pem")
        ctx.load_cert_chain(self.root/"worker.pem", self.root/"worker.key")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            with ctx.wrap_socket(raw, server_hostname="red.bk.test") as client:
                client.sendall(b"GET / HTTP/1.1\r\n\r\n")
                self.assertTrue(client.recv(100).startswith(b"HTTP/1.1 403"))
                return client.getpeercert()["serialNumber"]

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
