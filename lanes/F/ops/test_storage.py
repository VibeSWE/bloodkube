"""Storage guard and interrupted operations.

Mounts are made in a private user and mount namespace, by the ordinary user.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import unittest

import bkops
from test_ops import BINARY, TOOL, tree, wal

PYTHON = '/usr/bin/python3'
# Only the test itself may mount. The tools run without any capability.
PLAIN = ['setpriv', '--ambient-caps=-all', '--inh-caps=-all']

# Kill this process just before its Nth change, or report how many there are.
KILLER = '''
import os, runpy, signal, sys
limit, count, armed = int(sys.argv[1]), 0, False
CHANGES = {'os.rename', 'os.mkdir', 'os.chmod', 'os.link', 'os.remove', 'os.rmdir', 'os.utime',
           'subprocess.Popen', 'fsync'}
def hook(event, args):
    global count
    if armed and (event in CHANGES or event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR)):
        count += 1
        if count == limit:
            os.kill(os.getpid(), signal.SIGKILL)
sys.addaudithook(hook)
fsync = os.fsync
def audited(fd):
    sys.audit('fsync')
    fsync(fd)
os.fsync = audited
sys.argv = sys.argv[2:]
armed = True
try:
    runpy.run_path(sys.argv[0], run_name='__main__')
except SystemExit as e:
    assert not e.code, e.code
print('changes', count)
'''


class Home:
    def __init__(self, path):
        self.path = path
        self.state = path/'.local/state/bloodkube'
        self.library = path/'.local/lib/bloodkube'
        self.unit = path/'.config/systemd/user/bloodkube.service'

    def run(self, *command, cwd=None, **env):
        return sp.run([*map(str, command)], cwd=cwd or self.path, text=True, capture_output=True, timeout=60,
                      env=dict(HOME=str(self.path), PATH='/usr/bin', **env))

    def ops(self, *args, code=0):
        done = self.run(PYTHON, '-I', '-B', TOOL, *args)
        assert done.returncode == code and 'Traceback' not in done.stderr, done
        return done.stdout + done.stderr

    def install(self, *extra, binary=BINARY, code=0):
        return self.ops('install', binary, 'red', 'n1', 'combined', *extra, code=code)

    def killed(self, limit, *args):
        """The number of changes if the command finished, or None if it was killed."""
        done = self.run(PYTHON, '-I', '-B', '-c', KILLER, limit, TOOL, *args)
        if done.returncode == -9:
            return None
        assert done.returncode == 0, done
        return int(done.stdout.split()[-1])

    def checks(self):
        """The boot-check results that do not depend on credentials or systemd."""
        lines = self.ops('boot-check', code=75).splitlines()
        return [line.split()[1] for line in lines if line.startswith('ok ')]


class Interrupted(unittest.TestCase):
    def sweep(self, prepare, command, check):
        """Kill the command before each of its changes, every time in a new home."""
        def attempt(limit):
            with tempfile.TemporaryDirectory() as temp:
                home = Home(Path(temp))
                prepare(home)
                total = home.killed(limit, *command(home))
                try:
                    check(home, total is not None)
                except BaseException as e:
                    e.add_note(f'killed before change {limit}')
                    raise
                return total
        total = attempt(0)
        self.assertGreater(total, 10)
        with ThreadPoolExecutor(min(6, os.cpu_count())) as pool:
            self.assertEqual(set(pool.map(attempt, range(1, total+1))), {None})
        print(f'{self.id().rpartition(".")[2]}: {total} interruption points')

    def settled(self, home, releases):
        self.assertEqual(home.checks()[:3], ['installed', 'release', 'storage'])
        self.assertEqual(len(list(home.library.iterdir())), releases)
        self.assertEqual([p for p in home.path.rglob('*') if p.name.startswith(('.new-', '.bkops-'))
                          or p.name == 'storage.id.new'], [])
        self.assertEqual(sorted(p.name for p in home.state.iterdir()), ['identity', 'intent', 'storage.id'])

    def test_first_install(self):
        def check(home, _):
            if home.unit.exists():      # the last step, so all the others are complete
                self.assertEqual(home.checks()[:3], ['installed', 'release', 'storage'])
            home.install()
            self.settled(home, 1)
            self.assertIn('(unchanged)', home.install())
        self.sweep(lambda home: None, lambda home: ('install', BINARY, 'red', 'n1', 'combined'), check)

    def test_upgrade(self):
        def prepare(home):
            home.install()
            newer = home.path/'newer'
            newer.write_bytes(BINARY.read_bytes()+b'\0')
            newer.chmod(0o700)
            home.old = home.unit.read_text()

        def check(home, done):
            self.assertEqual(home.checks()[:3], ['installed', 'release', 'storage'])
            if done:
                self.assertNotEqual(home.unit.read_text(), home.old)
            home.install(binary=home.path/'newer')
            self.settled(home, 2)
            home.install()
            self.assertEqual(home.unit.read_text(), home.old)
        self.sweep(prepare, lambda home: ('install', home.path/'newer', 'red', 'n1', 'combined'), check)

    def test_restore_on_a_clean_host(self):
        """Only the archive and the binary reach the new home."""
        with tempfile.TemporaryDirectory() as temp:
            source = Home(Path(temp)/'source')
            source.path.mkdir()
            source.install()
            wal(source.state/'api', 3)
            (source.state/'workload/claim').mkdir(parents=True, mode=0o700)
            (source.state/'workload').chmod(0o700)
            (source.state/'workload/claim/marker').write_text('u4')
            archive, want = Path(temp)/'node.tar', tree(source.state)
            source.ops('backup', source.state, archive)
            shutil.rmtree(source.path)

            def check(home, done):
                if done or home.state.exists():     # published whole or not at all
                    self.assertEqual(tree(home.state), want)
                    home.ops('restore', BINARY, archive, home.state, code=65)
                else:
                    home.ops('restore', BINARY, archive, home.state)
                self.assertEqual(tree(home.state), want)
                home.install()
                self.assertEqual(tree(home.state), want)
                self.assertEqual(home.checks()[:3], ['installed', 'release', 'storage'])
            self.sweep(lambda home: home.state.parent.mkdir(parents=True),
                       lambda home: ('restore', BINARY, archive, home.state), check)

    def test_torn_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Home(Path(temp))
            home.install()
            name = (home.state/'storage.id').read_text()
            (home.state/'storage.id').write_text(name[:9])
            self.assertIn('damaged', home.install(code=65))
            (home.state/'storage.id').write_text(name)
            (home.state/'storage.id.new').write_text('')
            self.assertIn('skipped transient storage.id.new', home.ops('backup', home.state, home.path/'node.tar'))


class Mounts(unittest.TestCase):
    """State on a mounted disk, where 'data' is the mount point."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Home(Path(temp.name))
        self.data = self.home.path/'data'
        self.data.mkdir()
        self.home.state = self.state = self.data/'node'
        self.disks = [self.disk(name) for name in ('one', 'two')]

    def mount(self, *args):
        sp.run(['mount', *map(str, args)], check=True)
        self.addCleanup(sp.run, ['umount', '-l', str(args[-1])], stderr=sp.DEVNULL)

    def disk(self, name):
        path = self.home.path/name
        path.mkdir()
        self.mount('-t', 'tmpfs', name, path)
        return path

    def attach(self, source):
        self.mount('--bind', source, self.data)

    def detach(self):
        sp.run(['umount', str(self.data)], check=True)

    def install(self, *extra, **kwargs):
        return self.home.install('--state', self.state, *extra, **kwargs)

    def start(self, code, before=None):
        """Run the unit's own command. 77 is the binary asking for credentials."""
        line = next(x for x in self.home.unit.read_text().splitlines() if x.startswith('ExecStart='))
        command = ['sh', '-c', 'read line; exec "$@"', 'sh', *PLAIN, *shlex.split(line.partition('=')[2])]
        runtime = self.home.path/'run'
        runtime.mkdir(exist_ok=True, mode=0o700)
        with sp.Popen(command, cwd=self.state, text=True, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE,
                      env=dict(PATH='/usr/bin', RUNTIME_DIRECTORY=str(runtime))) as process:
            if before:
                before()
            out, err = process.communicate('\n', timeout=30)
        self.assertEqual(process.returncode, code, (out, err))
        return err

    def refused(self, code, text):
        """Neither starting nor installing may change what is there."""
        before, unit = tree(self.data), self.home.unit.read_text()
        self.assertIn(text, self.start(code))
        self.install(code=code)
        self.assertEqual((tree(self.data), self.home.unit.read_text()), (before, unit))
        self.assertNotIn('storage', self.home.checks())

    def test_guard(self):
        one, two = self.disks
        self.assertIn('not '+str(self.data), self.install('--mount', self.data, code=75))
        self.assertEqual(list(self.data.iterdir()), [])
        self.assertFalse(self.home.unit.exists())
        self.attach(one)
        self.install('--mount', self.data)
        self.start(77)
        self.assertIn('storage', self.home.checks())
        copy = ['cp', '-a', str(one/'node')]

        self.detach()
        self.install(code=75)
        self.assertEqual(list(self.data.iterdir()), [])
        self.state.mkdir(mode=0o700)
        self.refused(75, 'missing or swapped')
        self.assertEqual(list(self.state.iterdir()), [])
        # An old copy below the mount point has the right marker.
        self.state.rmdir()
        sp.run([*copy, str(self.data)], check=True)
        self.refused(75, 'missing or swapped')

        sp.run([*copy, str(two)], check=True)
        self.attach(two)
        self.refused(75, 'missing or swapped')
        self.detach()

        # Other directories on the right filesystem.
        for name in ('empty', 'other'):
            (one/name/'node').mkdir(parents=True, mode=0o700)
        self.attach(one/'empty')
        self.refused(75, 'no storage.id')
        self.detach()
        shutil.copytree(one/'node', one/'other/node', dirs_exist_ok=True)
        (one/'other/node/storage.id').write_text('0'*32+'\n')
        self.attach(one/'other')
        self.refused(65, 'another state directory')
        self.detach()

        self.attach(one)
        self.start(77)
        self.assertIn('(unchanged)', self.install())
        # A mount made after systemd entered the directory cannot redirect it.
        self.start(77, before=lambda: self.attach(two))
        self.detach()
        self.detach()
        self.start(75, before=lambda: self.attach(one))

        sp.run(['mount', '-o', 'remount,bind,ro', str(self.data)], check=True)
        self.refused(75, 'read-only')
        sp.run(['mount', '-o', 'remount,bind,rw', str(self.data)], check=True)
        (self.state/'api').mkdir(mode=0o700)
        (two/'api').mkdir(mode=0o700)
        self.mount('--bind', two/'api', self.state/'api')
        self.refused(65, 'separate mount')
        sp.run(['umount', str(self.state/'api')], check=True)
        self.start(77)

        # A deliberate move needs confirmation.
        self.detach()
        self.attach(two)
        self.install(code=75)
        self.assertIn('(written)', self.install('--accept-storage'))
        self.start(77)
        self.detach()
        self.attach(one)
        self.refused(75, 'missing or swapped')

    def test_unguarded_unit_is_upgraded_only_with_its_state(self):
        self.attach(self.disks[0])
        self.install()
        text = self.home.unit.read_text()
        old = bkops.re.sub(r'--storage \S+ ', '', text)
        self.home.unit.write_text(old)
        (self.state/'storage.id').unlink()
        self.assertEqual(self.home.checks(), [])
        self.detach()
        self.state.mkdir(mode=0o700)
        self.assertIn('not initialized', self.install(code=75))
        self.assertEqual((list(self.state.iterdir()), self.home.unit.read_text()), ([], old))
        self.attach(self.disks[0])
        self.install()
        self.start(77)

    def test_filesystem_identity(self):
        plain = self.home.path/'plain'
        plain.mkdir()
        self.mount('-t', 'ramfs', 'plain', plain)
        self.assertIn('cannot identify the ramfs', self.home.install('--state', plain/'node', code=69))
        self.assertFalse(self.home.unit.exists())
        if tuple(map(int, os.uname().release.split('-')[0].split('.')[:2])) < (6, 9):
            self.skipTest('FS_IOC_GETFSUUID needs Linux 6.9')
        kinds, bkops.FSID = bkops.FSID, ()      # use the route for XFS and others
        try:
            names = []
            for path in self.disks:
                with bkops.opened(path) as fd:
                    names.append(bkops.filesystem(fd))
        finally:
            bkops.FSID = kinds
        self.assertRegex(names[0], '^tmpfs:[0-9a-f]{32}$')
        self.assertNotEqual(*names)


if __name__ == '__main__':
    if 'Interrupted' not in sys.argv[1:] and 'BK_MOUNTS' not in os.environ:
        os.environ['BK_MOUNTS'] = '1'
        os.execvp('unshare', ['unshare', '--user', '--map-current-user', '--mount', '--keep-caps',
                              '--propagation', 'private', sys.executable, '-B', *sys.argv])
    unittest.main()
