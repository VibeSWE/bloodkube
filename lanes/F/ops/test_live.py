"""The unit under a real systemd user manager that exists only for this test.

bwrap supplies private PID, network, IPC and cgroup namespaces, empty /run and
/tmp and a temporary home. The state lives on a tmpfs "disk" bound into it. The host's service managers are never contacted.
"""
import ctypes
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
LANE = HERE.parent
REPO = LANE.parent.parent
sys.path.insert(0, str(LANE))
from fixtures import PODS, request

if not __debug__:
    raise RuntimeError('assertions required')
PYTHON = '/usr/bin/python3'
DEPLOYMENTS = '/apis/apps/v1/namespaces/ns/deployments'
SERVICES = '/api/v1/namespaces/ns/services'


def outer(binary, previous=None):
    """Run the inner half in a child cgroup of this process's own cgroup."""
    line = Path('/proc/self/cgroup').read_text().strip()
    assert line.startswith('0::/'), 'cgroup v2 is required'
    group = Path('/sys/fs/cgroup'+line[3:])/f'bkops-{os.getpid()}'
    group.mkdir()
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp)/'run').mkdir(mode=0o700)
        try:
            args = ['bwrap', '--unshare-user', '--unshare-pid', '--unshare-net', '--unshare-ipc', '--unshare-cgroup',
                    '--die-with-parent', '--clearenv', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc',
                    '--tmpfs', '/tmp', '--tmpfs', '/run', '--dir', '/run/systemd/system',
                    '--tmpfs', '/var/lib/systemd', '--dir', '/var/lib/systemd/linger', '--cap-add', 'CAP_SYS_ADMIN',
                    '--bind', temp, '/tmp/home', '--ro-bind', str(binary), '/tmp/bloodkube',
                    '--ro-bind', str(REPO), '/tmp/repo', '--bind', str(group), '/sys/fs/cgroup',
                    '--setenv', 'HOME', '/tmp/home', '--setenv', 'XDG_RUNTIME_DIR', '/tmp/home/run',
                    '--setenv', 'PATH', '/usr/bin', '--chdir', '/tmp/home',
                    PYTHON, '-Bu', '/tmp/repo/lanes/F/ops/test_live.py', 'inner']
            if previous is not None:
                index = args.index(PYTHON)
                args[index:index] = ['--ro-bind', str(previous), '/tmp/previous']
            return sp.run(args, timeout=180, preexec_fn=lambda: (group/'cgroup.procs').write_text('0')).returncode
        finally:
            (group/'cgroup.kill').write_text('1')
            for _ in range(100):
                if 'populated 0' in (group/'cgroup.events').read_text():
                    break
                time.sleep(.05)
            for path, _, _ in os.walk(group, topdown=False):
                os.rmdir(path)
            # systemd leaves mode 000 placeholders in its runtime directory.
            for path, _, _ in os.walk(temp):
                os.chmod(path, 0o700)


HOME = Path('/tmp/home')
STATE = HOME/'.local/state/bloodkube'
WORK = STATE/'workload'
ADMIN, ISSUER, LOG = HOME/'admin', HOME/'issuer', HOME/'node.log'
UNIT = 'bloodkube.service'
DISKS = Path('/tmp/disks')
LIBC = ctypes.CDLL(None, use_errno=True)


def mount(source, target, kind=None, flags=0):
    if LIBC.mount(os.fsencode(source), os.fsencode(target), kind, flags, None):
        raise OSError(ctypes.get_errno(), f'mount {target}')


def disks():
    """Make three filesystems. Only this process keeps the right to mount."""
    os.unshare(os.CLONE_NEWNS)
    assert LIBC.prctl(47, 4, 0, 0, 0) == 0      # PR_CAP_AMBIENT_CLEAR_ALL
    for name in ('main', 'swapped', 'new'):
        (DISKS/name).mkdir(parents=True)
        mount('disk', DISKS/name, b'tmpfs')
    STATE.parent.mkdir(parents=True)
    attach('main')


def attach(name):
    mount(DISKS/name, STATE.parent, flags=4096)     # MS_BIND


def detach():
    if LIBC.umount2(os.fsencode(STATE.parent), 0):
        raise OSError(ctypes.get_errno(), 'umount')


def systemctl(*args, check=True):
    return sp.run(['systemctl', '--user', *args], check=check, capture_output=True, text=True, timeout=90)


def show(name):
    return systemctl('show', '-P', name, UNIT).stdout.strip()


def until(probe, what, limit=30):
    end = time.monotonic()+limit
    while time.monotonic() < end:
        value = probe()
        if value:
            return value
        time.sleep(.1)
    raise AssertionError(f'timed out: {what}\n{LOG.read_text() if LOG.exists() else ""}')


def manager():
    """Start a user manager. It starts enabled units, as it does at boot."""
    process = sp.Popen(['/usr/lib/systemd/systemd', '--user', '--log-target=console'],
                       stdout=(HOME/'manager.log').open('ab'), stderr=sp.STDOUT)
    until(lambda: systemctl('is-system-running', check=False).stdout.strip() in ('running', 'degraded'), 'manager')
    return process


def ops(*args, code=0):
    done = sp.run([PYTHON, '-B', HERE/'bkops.py', *map(str, args)], capture_output=True, text=True, timeout=60)
    assert done.returncode == code, done
    return done.stdout


def enroll(*args):
    sp.run([PYTHON, '-B', LANE/'enrollment/enroll.py', *args], check=True, stdout=sp.DEVNULL, timeout=60)


def install(*extra):
    return ops('install', '/tmp/bloodkube', 'red', 'n1', 'combined', *extra)


def inside(*command):
    """The documented way to reach the API in the node's namespaces."""
    return sp.run(['nsenter', '-t', show('MainPID'), '-U', '-n', '--preserve-credentials', '--', *map(str, command)],
                  capture_output=True, text=True, timeout=15)


def port():
    """The port of the newest server belonging to the current supervisor."""
    lines = [line.split() for line in LOG.read_text().splitlines() if line.startswith('ready server ')]
    for _, _, pid, number in reversed(lines):
        try:
            parent = Path('/proc', pid, 'stat').read_text().rpartition(')')[2].split()[1]
        except FileNotFoundError:
            continue
        if parent == show('MainPID'):
            return number
    return None


def api(method, path, body=None, code=200):
    number = until(port, 'server')
    done = inside(PYTHON, '-B', __file__, 'client', number, method, path, json.dumps(body), code)
    assert done.returncode == 0, done
    return json.loads(done.stdout)


def serving():
    """The live Pod UID, sandbox PID and retained marker once everything is ready."""
    def probe():
        if not port():
            return None
        pods = api('GET', PODS)['items']
        if len(pods) != 1 or not pods[0]['status'].get('conditions') or not (WORK/'journal').exists():
            return None
        journal = json.loads((WORK/'journal').read_text())
        uid = pods[0]['metadata']['uid']
        alive = Path('/proc', str(journal['pid'])).exists()
        if pods[0]['status']['conditions'][0]['status'] != 'True' or journal['active']['uid'] != uid \
                or journal['status'] != -1 or not journal['pid'] or not alive:
            return None
        return uid, journal['pid'], (WORK/'claim/marker').read_text()
    return until(probe, 'ready Pod')


def revision():
    return api('GET', PODS)['metadata']['resourceVersion']


def members():
    return set(Path('/sys/fs/cgroup'+show('ControlGroup'), 'cgroup.procs').read_text().split())


def log_to_file():
    """A drop-in replaces the absent journal, and must survive reinstallation."""
    dropin = HOME/f'.config/systemd/user/{UNIT}.d/log.conf'
    dropin.parent.mkdir()
    dropin.write_text(f'[Service]\nStandardOutput=append:{LOG}\nStandardError=inherit\n')
    return dropin


def leave(process):
    systemctl('stop', UNIT)
    systemctl('exit', check=False)
    process.wait(timeout=60)


def refusing():
    """Wait until the service has been refused and has tried again."""
    first = int(show('NRestarts'))
    until(lambda: int(show('NRestarts')) > first+1 and show('ExecMainStatus') == '75', 'storage refusal')
    assert not (STATE/'api/store.wal.next').exists() and not port()


def storage(process, expected, before):
    # Lost while stopped, with a writable empty directory in its place.
    systemctl('stop', UNIT)
    detach()
    STATE.mkdir(mode=0o700)
    systemctl('start', UNIT, check=False)
    refusing()
    assert not list(STATE.iterdir())
    attach('swapped')
    shutil.copytree(DISKS/'main/bloodkube', STATE, symlinks=True)
    refusing()
    detach()
    attach('main')      # no start command follows
    assert serving()[::2] == expected and revision() == before
    print('PASS missing, empty and swapped storage refused, returned storage started by itself')

    leave(process)
    detach()
    process = manager()
    refusing()
    assert not list(STATE.iterdir())
    attach('main')
    assert serving()[::2] == expected and revision() == before
    print('PASS a boot before the storage was mounted waited for it')
    return process


def clean_host(process, expected, before):
    """Keep only the archive, the issuer and the administrator's client."""
    archive = HOME/'last.tar'
    systemctl('stop', UNIT)
    ops('backup', STATE, archive)
    leave(process)
    detach()
    for name in ('.config', '.local'):
        shutil.rmtree(HOME/name)
    LOG.unlink()
    STATE.parent.mkdir(parents=True)
    attach('new')
    process = manager()
    assert show('LoadState') == 'not-found'
    ops('restore', '/tmp/bloodkube', archive, STATE)
    enroll('enroll', ISSUER, STATE)
    assert 'enroll this node' not in install('--mount', STATE.parent)
    log_to_file()
    systemctl('daemon-reload')
    systemctl('enable', UNIT)
    systemctl('start', UNIT)
    assert serving()[::2] == expected and revision() == before
    linger = Path('/var/lib/systemd/linger', pwd.getpwuid(os.getuid()).pw_name)
    assert 'failed  lingering' in ops('boot-check', code=75)
    linger.touch()      # what loginctl enable-linger records
    assert 'failed' not in ops('boot-check')
    leave(process)
    process = manager()
    assert serving()[::2] == expected and revision() == before
    print('PASS restored on a clean host with a new disk, and started again at the next boot')
    return process


def inner():
    disks()
    process = manager()
    upgrading = Path('/tmp/previous').is_dir()
    if upgrading:
        sp.run([PYTHON, '-B', '/tmp/previous/bkops.py', 'install',
                '/tmp/previous/bloodkube', 'red', 'n1', 'combined'], check=True)
    else:
        assert 'enroll this node' in install()
    enroll('init-ca', ISSUER, 'red')
    enroll('enroll', ISSUER, STATE)
    ADMIN.mkdir(mode=0o700)
    enroll('enroll', ISSUER, ADMIN, '--admin')
    dropin = log_to_file()
    sp.run(['systemd-analyze', '--user', 'verify', HOME/'.config/systemd/user'/UNIT], check=True)
    systemctl('daemon-reload')
    systemctl('enable', UNIT)
    systemctl('start', UNIT)
    api('POST', DEPLOYMENTS, json.loads((REPO/'integration/c/deployment.json').read_text()), 201)
    api('POST', SERVICES, json.loads((REPO/'integration/c/service.json').read_text()), 201)
    uid, sandbox, marker = serving()
    until(lambda: LOG.read_text().count('ready worker') >= 3, 'routed worker')
    print('PASS enrolled node serves the packaged workload under the unit', uid, sandbox)

    if upgrading:
        before = revision()
        systemctl('stop', UNIT)
        wal = (STATE/'api/store.wal').read_bytes()
        assert wal and not (STATE/'storage.id').exists()
        install()
        assert (STATE/'storage.id').exists()
        systemctl('daemon-reload')
        systemctl('start', UNIT)
        new = serving()
        assert new[::2] == (uid, marker) and revision() == before
        assert (STATE/'api/store.wal').read_bytes() == wal
        sandbox = new[1]
        print('PASS C8 upgrade preserved WAL, Pod, revision and claim under guarded unit')

    main = show('MainPID')
    assert '(unchanged)' in install() and show('MainPID') == main and dropin.exists()
    systemctl('daemon-reload')
    assert show('MainPID') == main
    ops('backup', STATE, HOME/'live.tar', code=75)
    print('PASS repeated install left the node running, live backup refused')

    for count, number in enumerate((signal.SIGKILL, signal.SIGTERM), 1):
        main, old, before = show('MainPID'), members(), revision()
        assert len(old) > 3
        os.kill(int(main), number)
        until(lambda: show('NRestarts') == str(count) and show('MainPID') not in ('0', main), 'restart')
        new = serving()
        assert new[0] == uid and new[1] != sandbox and new[2] == marker and revision() == before
        assert not old & members() and not any(Path('/proc', pid).exists() for pid in old)
        sandbox = new[1]
        print(f'PASS restarted after {number.name}, same Pod, revision and claim, no orphans', new)

    before = revision()
    systemctl('stop', UNIT)
    assert show('ActiveState') == 'inactive' and show('Result') == 'success'
    last = max(WORK.glob('exit-*'), key=lambda p: int(p.name[5:]))
    assert json.loads(last.read_text())['status'] == 37 and not (WORK/'root').exists()
    time.sleep(3)
    assert show('ActiveState') == 'inactive'
    print('PASS stop drained the workload with exit 37 and stayed stopped')

    archive = HOME/'node.tar'
    ops('backup', STATE, archive)
    assert b'PRIVATE KEY' not in archive.read_bytes()
    STATE.rename(STATE.with_name('old'))
    ops('restore', '/tmp/bloodkube', archive, STATE)
    systemctl('start', UNIT, check=False)
    until(lambda: show('ActiveState') == 'failed', 'credential failure')
    time.sleep(3)
    assert show('ExecMainStatus') == '77' and show('NRestarts') == '0'
    print('PASS a restored node without credentials fails once and is not retried')
    enroll('enroll', ISSUER, STATE)
    systemctl('start', UNIT)
    assert serving()[::2] == (uid, marker) and revision() == before
    print('PASS restored and enrolled node kept its Pod, revision and claim')

    systemctl('exit', check=False)
    process.wait(timeout=60)
    process = manager()     # no start command follows
    assert serving()[::2] == (uid, marker) and revision() == before
    print('PASS a new user manager started the enabled node')
    process = storage(process, (uid, marker), before)
    leave(clean_host(process, (uid, marker), before))


if __name__ == '__main__':
    if sys.argv[1] == 'inner':
        try:
            inner()
        except BaseException:
            for name in ('manager.log', 'node.log'):
                if (HOME/name).exists():
                    print(f'--- {name}\n' + (HOME/name).read_text()[-6000:], file=sys.stderr)
            raise
    elif sys.argv[1] == 'client':
        number, method, path, body, code = sys.argv[2:]
        print(json.dumps(request(ADMIN, int(number), method, path, json.loads(body), code=int(code))))
    else:
        missing = [name for name in ('bwrap', 'nsenter', 'systemctl', 'openssl') if not shutil.which(name)]
        assert not missing, f'missing {missing}'
        previous = Path(sys.argv[2]).resolve(strict=True) if len(sys.argv) == 3 else None
        sys.exit(outer(Path(sys.argv[1]).resolve(), previous))
