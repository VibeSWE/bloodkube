"""Install, backup and restore in temporary directories. No service manager."""
import fcntl
import io
import json
import os
from pathlib import Path
import platform
import subprocess as sp
import sys
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fixtures import provision

TOOL = HERE/'bkops.py'
ENROLL = HERE.parent/'enrollment/enroll.py'
BINARY = Path(os.environ['BK_BINARY']).resolve()
TARGET = {'x86_64': 'linux/amd64', 'aarch64': 'linux/arm64'}[platform.machine()]


def tree(root):
    """Every path with its type, mode and content. Never follows a symlink."""
    out = {}
    for path in sorted(root.rglob('*')):
        st = path.lstat()
        out[str(path.relative_to(root))] = (oct(st.st_mode), path.read_bytes() if path.is_file() else None)
    return out


def wal(api, count):
    """Write real records with the binary's own store role."""
    api.mkdir(mode=0o700, exist_ok=True)
    batch = [dict(op='put', request=f'r{i}', key=f'k{i}', revision=0, value='v') for i in range(count)]
    out = sp.run([BINARY, 'store', api], input=json.dumps(batch), text=True, capture_output=True, check=True).stdout
    assert out.count('"ok"') == count, out


class Ops(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.state = self.home/'.local/state/bloodkube'
        self.library = self.home/'.local/lib/bloodkube'
        self.unit = self.home/'.config/systemd/user/bloodkube.service'

    def ops(self, *args, code=0):
        # An empty PATH shows that no external program is needed.
        done = sp.run(['/usr/bin/python3', '-I', '-B', TOOL, *map(str, args)], cwd=self.home, text=True,
                      env=dict(HOME=str(self.home), PATH='/absent'), capture_output=True, timeout=60)
        self.assertEqual(done.returncode, code, done)
        self.assertNotIn('Traceback', done.stderr)
        return done.stdout + done.stderr

    def install(self, *extra, node='n1', role='combined', binary=BINARY, code=0):
        return self.ops('install', binary, 'red', node, role, *extra, code=code)

    def node(self):
        """An installed, stopped node with credentials, records and a claim."""
        self.install()
        provision(self.state)
        wal(self.state/'api', 3)
        (self.state/'api/controllers').write_text('v1')
        (self.state/'workload/claim/empty').mkdir(parents=True, mode=0o700)
        (self.state/'workload').chmod(0o700)
        (self.state/'workload/claim').chmod(0o700)
        (self.state/'workload/claim/marker').write_text('u4')
        (self.state/'workload/claim/marker').chmod(0o400)

    def test_install_is_idempotent(self):
        self.assertIn('enroll this node', self.install())
        before = {p: p.stat().st_mtime_ns for p in self.home.rglob('*')}
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        self.assertIn('(unchanged)', self.install())
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.home.rglob('*') if p != self.library},
                         {p: t for p, t in before.items() if p != self.library})
        provision(self.state)
        self.assertNotIn('enroll this node', self.install())
        unit = self.unit.read_text()
        self.assertIn('/bloodkube --controllers\n', unit)
        self.assertEqual(len(list(self.library.iterdir())), 1)

    def test_upgrade_keeps_old_release(self):
        self.install()
        old = self.unit.read_text()
        newer = self.home/'newer'
        newer.write_bytes(BINARY.read_bytes() + b'\0')
        newer.chmod(0o700)
        (self.library/'.new-interrupted').mkdir()
        self.assertIn('(written)', self.install(binary=newer))
        self.assertNotEqual(self.unit.read_text(), old)
        self.assertEqual(len(list(self.library.iterdir())), 2)
        self.install()
        self.assertEqual(self.unit.read_text(), old)

    def test_install_refuses_conflicts_without_changes(self):
        self.install()
        before = tree(self.home)
        self.install('--api-only', code=65)
        self.install('--state', self.home/'other', code=65)
        self.install(role='server', code=65)
        self.install(node='n2', code=64)
        self.install('--unit', '../escape', code=64)
        self.install('--state', self.home/'has space', code=64)
        self.install('--state', self.home/'has%h', code=64)
        self.assertEqual(tree(self.home), before)
        # The binary rejects another identity even under another unit name.
        self.install('--unit', 'second', role='server', code=65)
        self.assertEqual(tree(self.home), before)
        self.state.chmod(0o755)
        self.install(code=75)
        self.state.chmod(0o700)
        self.unit.write_text('[Service]\nExecStart=/bin/true\n')
        self.install(code=65)
        self.unit.unlink()
        self.unit.symlink_to('/dev/null')       # a masked unit
        self.install(code=65)

    def test_install_rejects_modified_release(self):
        self.install()
        copy, = self.library.glob('*/bloodkube')
        copy.chmod(0o700)
        copy.write_bytes(b'changed')
        self.install(code=65)

    def test_backup_round_trip(self):
        self.node()
        (self.state/'workload/root').mkdir()
        (self.state/'api/store.wal.next').write_text('partial')
        archive = self.home/'node.tar'
        said = self.ops('backup', self.state, archive)
        self.assertIn('skipped transient workload/root', said)
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        self.ops('backup', self.state, archive, code=65)
        (self.state/'workload/root').rmdir()
        (self.state/'api/store.wal.next').unlink()
        before = tree(self.state)

        self.assertIn('valid v0 red n1', self.ops('verify', BINARY, archive))
        self.ops('restore', BINARY, archive, self.state, code=65)
        self.assertEqual(tree(self.state), before)
        self.state.rename(self.home/'old')
        self.ops('restore', BINARY, archive, self.state)
        self.assertEqual(tree(self.state), before)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        sp.run([BINARY, 'doctor'], cwd=self.state, check=True, capture_output=True)
        self.assertIn('duplicate', self.install())
        self.assertEqual(list(self.home.rglob('.bkops-*')), [])
        empty = self.home/'empty'
        empty.mkdir(mode=0o700)
        self.ops('restore', BINARY, archive, empty)
        self.assertEqual(tree(empty), before)

    def test_backup_refuses_live_or_unsupported_state(self):
        self.node()
        archive = self.home/'node.tar'
        for directory in ('.', 'api', 'workload'):
            lock = os.open(self.state/directory, os.O_RDONLY)
            fcntl.flock(lock, fcntl.LOCK_SH)
            self.assertIn('stop the node first', self.ops('backup', self.state, archive, code=75))
            os.close(lock)
        self.ops('backup', self.state, self.state/'node.tar', code=64)
        link = self.state/'workload/claim/link'
        link.symlink_to('/etc/passwd')
        self.ops('backup', self.state, archive, code=65)
        link.unlink()
        os.mkfifo(link)
        self.ops('backup', self.state, archive, code=65)
        link.unlink()
        (self.state/'intent').write_text('other')
        self.ops('backup', self.state, archive, code=65)
        self.assertFalse(archive.exists())
        self.assertEqual(list(self.home.rglob('.bkops-*')), [])

    def rejects(self, archive):
        target = self.home/'target'
        self.ops('restore', BINARY, archive, target, code=65)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.home.rglob('.bkops-*')), [])

    def test_restore_rejects_damage(self):
        self.node()
        good = self.home/'node.tar'
        self.ops('backup', self.state, good)
        data, bad = good.read_bytes(), self.home/'bad.tar'
        for cut in (0, 100, 512, len(data)//2, data.rindex(b'MANIFEST.json')):
            bad.write_bytes(data[:cut])
            self.rejects(bad)
        for needle in (b'BEGIN PRIVATE KEY', b'"sha256": "', b'v0 red n1'):
            at = data.index(needle) + len(needle)
            bad.write_bytes(data[:at] + bytes([data[at] ^ 1]) + data[at+1:])
            self.rejects(bad)

    def test_restore_rejects_hostile_entries(self):
        self.node()
        good = self.home/'node.tar'
        self.ops('backup', self.state, good)
        outside = self.home/'outside'

        def entry(name, kind=tarfile.REGTYPE, link=''):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, link
            return info
        cases = [[entry('../outside')], [entry(str(outside))], [entry('a/../../outside')], [entry('identity')],
                 [entry('d', tarfile.SYMTYPE, str(self.home)), entry('d/outside')],
                 [entry('h', tarfile.LNKTYPE, 'identity')], [entry('p', tarfile.FIFOTYPE)],
                 [entry('missing/parent')], [entry('unlisted')]]
        for extra in cases:
            bad = self.home/'bad.tar'
            with tarfile.open(good) as source, tarfile.open(bad, 'w') as out:
                for info in source:
                    if info.name == 'MANIFEST.json':
                        for item in extra:
                            out.addfile(item, io.BytesIO())
                    out.addfile(info, source.extractfile(info) if info.isreg() else None)
            with self.subTest(extra[0].name):
                self.rejects(bad)
                self.assertFalse(outside.exists())

    def test_restore_checks_the_wal_and_reports_credentials(self):
        self.node()
        (self.state/'worker.pem').unlink()
        archive = self.home/'node.tar'
        self.ops('backup', self.state, archive)
        self.assertIn('warning: credentials', self.ops('verify', BINARY, archive))
        # A faithful copy of a damaged WAL must still not be published.
        log = bytearray((self.state/'api/store.wal').read_bytes())
        log[20] ^= 1
        (self.state/'api/store.wal').write_bytes(log)
        bad = self.home/'bad.tar'
        self.ops('backup', self.state, bad)
        self.assertIn('store exited', self.ops('restore', BINARY, bad, self.home/'target', code=1))
        self.assertFalse((self.home/'target').exists())

    def enroll(self, *args):
        sp.run([sys.executable, '-B', ENROLL, *args], check=True, capture_output=True, timeout=60)

    def test_enrolled_credentials_stay_out_of_the_archive(self):
        self.install()
        wal(self.state/'api', 3)
        issuer, archive = self.home/'issuer', self.home/'node.tar'
        self.enroll('init-ca', issuer, 'red')
        self.enroll('enroll', issuer, self.state)
        self.enroll('renew', issuer, self.state)
        self.assertNotIn('enroll this node', self.install())
        before = tree(self.state)
        said = self.ops('backup', self.state, archive)
        self.assertEqual(tree(self.state), before)
        for name in ('ca.pem', 'server.key', 'worker.key', 'credentials'):
            self.assertIn(f'omitted credential {name}\n', said)
        self.assertNotIn('contains private keys', said)
        self.assertNotIn(b'PRIVATE KEY', archive.read_bytes())
        self.assertNotIn(b'BEGIN CERTIFICATE', archive.read_bytes())

        restored = self.home/'restored'
        self.assertIn('enroll the node', self.ops('restore', BINARY, archive, restored))
        self.assertEqual(sorted(p.name for p in restored.iterdir()), ['api', 'identity', 'intent', 'storage.id'])
        self.assertEqual(sp.run([BINARY, 'doctor'], cwd=restored, capture_output=True).returncode, 77)
        self.enroll('enroll', issuer, restored)
        sp.run([BINARY, 'doctor'], cwd=restored, check=True, capture_output=True)

        # Only the exact managed shape is exempt from the symlink rule.
        other = self.home/'other.tar'
        for name, target in (('ca.pem', '/etc/passwd'), ('server.key', 'credentials/current/worker.key'),
                             ('extra.pem', 'credentials/current/extra.pem'), ('credentials', 'issuer')):
            path, kept = self.state/name, self.home/'kept'
            if os.path.lexists(path):
                path.rename(kept)
            path.symlink_to(target)
            with self.subTest(name):
                self.ops('backup', self.state, other, code=65)
            path.unlink()
            if os.path.lexists(kept):
                kept.rename(path)
        (self.state/'credentials/notes').write_text('would be lost')
        self.ops('backup', self.state, other, code=65)
        self.assertFalse(other.exists())

    def test_stop_without_a_supervisor(self):
        env = dict(RUNTIME_DIRECTORY=str(self.home), MAINPID=str(os.getpid()))
        sp.run(['/usr/bin/python3', TOOL, 'stop'], env=env, check=True, timeout=10)
        sp.run(['/usr/bin/python3', TOOL, 'stop'], env={}, check=True, timeout=10)


if __name__ == '__main__':
    unittest.main()
