"""F owns the services. Observe D/E exclusively through CLI and OS state."""
import json
import os
from pathlib import Path
import platform
import select
import signal
import socket
import subprocess as sp
import sys
import tempfile
import time
from fixtures import provision, seed

if not __debug__ or os.getpid() != 1 or os.readlink('/proc/self/ns/net') == sys.argv[1]:
    raise RuntimeError('disposable namespaces and assertions required')
assert socket.if_nameindex() == [(1, 'lo')]
sp.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
exe = str(Path('bloodkube').resolve())
env = dict(PATH='/absent', HOME='/absent', OPENSSL_MODULES='/absent', OPENSSL_CONF='/absent')
target = {'x86_64': 'linux/amd64', 'aarch64': 'linux/arm64'}[platform.machine()]
event = json.loads(Path('input.json').read_text())[0]


def inventory():
    return [sp.check_output(cmd.split()) for cmd in
            ('ip -4 rule', 'ip -4 addr', 'ip -4 route', 'ss -H -lntu')]


def cli(*args, code=0):
    p = sp.run([exe, *args], cwd=root, env=env, stdin=sp.DEVNULL,
               capture_output=True, timeout=10, text=True)
    assert p.returncode == code, (p, args)
    return p.stdout.strip()


def ready(role):
    assert select.select([group.stdout], [], [], 12)[0], 'readiness timeout'
    fields = group.stdout.readline().decode().split()
    assert fields[:2] == ['ready', role], (fields, group.poll())
    print(*fields)
    return tuple(map(int, fields[2:]))


def observed():
    journal = json.loads((work/'journal').read_text())
    assert journal['active'] == event and journal['logs'] == 'A' and journal['status'] == -1
    pid = journal['pid']
    net = os.readlink(f'/proc/{pid}/ns/net')
    assert net != os.readlink('/proc/self/ns/net')
    assert (work/'claim/marker').read_bytes() == b'u1'
    return pid, net, socket.if_nametoindex('bke1'), (work/'claim/marker').stat().st_ino


baseline = inventory()
for role in ('server', 'worker', 'combined'):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        provision(root)
        work = root/'workload'
        work.mkdir(mode=0o700)
        (work/'input.json').write_text(json.dumps([event]))
        args = 'red', 'n1', role, target
        assert cli('apply', *args).startswith('install ')
        assignment = root/'assignment'
        if role != 'server':
            assignment.write_text('ns/p u1 n2')
            cli('start', code=77)
            assert not (work/'journal').exists()
        assignment.write_text('ns/p u1 n1')
        group = sp.Popen([exe, 'start'], cwd=root, env=env, stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0)
        try:
            if role != 'worker':
                server, port = ready('server')
            if role == 'server':
                assert cli('status').endswith('server running')
                assert not (work/'journal').exists() and socket.if_nameindex() == [(1, 'lo')]
            else:
                worker, zero = ready('worker')
                assert zero == 0 and cli('status').endswith('worker running')
                identity = observed()
                assert cli('apply', *args) == 'duplicate red'
                assert 'credentials ok' in cli('doctor')
                cli('service', 'worker', code=75)
                if role == 'combined':
                    assert seed(root, port)['metadata']['uid'] == event['uid']
                    get = 'kubectl', 'get', 'pod', 'ns/p', str(port)
                    assert json.loads(cli(*get))['metadata']['uid'] == event['uid']
                    (root/'worker.key').rename(root/'held')
                    group.stdin.write(b'w')
                    assert not select.select([group.stdout], [], [], .3)[0]
                    assert Path(f'/proc/{worker}').exists() and observed() == identity
                    (root/'held').rename(root/'worker.key')
                if role == 'combined' and os.environ.get('BK_SOAK') == '1':
                    time.sleep(32)
                    assert group.poll() is None and observed() == identity
                    print('PASS live beyond the old 10/15/30 second fixture deadlines')
                group.stdin.write(b'w')
                replacement, _ = ready('worker')
                assert worker != replacement and observed() == identity
                os.kill(replacement, signal.SIGKILL)
                adopted, _ = ready('worker')
                assert adopted != replacement and observed() == identity
                if role == 'combined':
                    assert json.loads(cli(*get))['metadata']['uid'] == 'u1'
                    group.stdin.write(b's')
                    new_server, port = ready('server')
                    assert server != new_server and observed() == identity
                    assert json.loads(cli(*get[:-1], str(port)))['metadata']['uid'] == 'u1'
                print('PASS stable sandbox PID, netns, interface and volume inode', *identity)
        finally:
            group.stdin.close()
            assert group.wait(timeout=10) == 0
        assert 'running' not in cli('status')
        if role != 'server':
            final = json.loads((work/'journal').read_text())
            assert final['status'] == 37 and final['logs'] == 'ABC'
            assert len(list(work.glob('exit-*'))) == 1 and not (work/'root').exists()
            assert not Path(f"/proc/{identity[0]}").exists()
        assert inventory() == baseline, inventory()
        print('PASS', role, 'role and clean shutdown')
