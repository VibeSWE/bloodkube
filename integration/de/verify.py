"""Observe the real D/E processes from PID 1 of the disposable node."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess as sp
import sys

if not __debug__ or os.getpid() != 1 or os.readlink('/proc/self/ns/net') == sys.argv[1]:
    raise RuntimeError('isolated namespaces and assertions required')

exe = str(Path('bloodkube').resolve())
image = Path('image.tar').read_bytes()
assert image in Path(exe).read_bytes()
assert socket.if_nameindex() == [(1, 'lo')]
sp.run(['ip', 'link', 'set', 'lo', 'up'], check=True)


def inventory():
    return [sp.check_output(cmd.split()) for cmd in
            ('ip -4 rule', 'ip -4 route', 'ip -4 addr', 'ss -H -lntu')]


baseline = inventory()
events = json.loads(Path('input.json').read_text())
expected = json.loads(Path('golden.json').read_text())['results']
# A fresh Pod starts at attempt one. A delayed assignment for the old Pod
# and a duplicated final exit must not start or retire another sandbox.
replacement = dict(op='assign', uid='u2', attempt=1, node='n1', revision=4)
redelivery = dict(events[2], revision=5)
done = dict(replacement, op='exit', revision=6)
events.extend([replacement, events[2], redelivery, done, done])
expected += [dict(code=code, effect=effect, value='u2/1', retry='none')
             for code, effect in [('ok', 'start u2/1'), ('stale', ''), ('stale', ''), ('ok', ''), ('ok', '')]]
state = Path('runtime-state')
state.mkdir(mode=0o700)
(state/'input.json').write_text(json.dumps(events))
(state/'pending').write_text('incomplete')
(state/'root/etc').mkdir(parents=True)
(state/'root/etc/resolv.conf').write_text('abandoned')
env = dict(PATH='/absent', HOME='/absent', XDG_CACHE_HOME='/absent')
# The ordinary path must not inject faults or synthesize a replacement Pod.
normal = Path('normal-state')
normal.mkdir(mode=0o700)
(normal/'input.json').write_text(json.dumps([events[0]]))
control = sp.run([exe, 'runtime'], cwd=normal, capture_output=True, text=True,
                 timeout=25, env=env, stdin=sp.DEVNULL)
if control.returncode:
    print(control.stderr, file=sys.stderr)
control.check_returncode()
assert json.loads(control.stdout) == expected[0]
assert 'SIGKILL' not in control.stderr and control.stderr.count(' adopted=') == 1
assert control.stderr.count('sandbox DNS ') == 1 and len(list(normal.glob('exit-*'))) == 1
assert inventory() == baseline
print('PASS normal startup: one recorded assignment, one sandbox, no injected kill')
result = sp.run([exe, 'runtime', '--interrupt-worker'], cwd=state, capture_output=True, text=True,
                timeout=35, env=env, stdin=sp.DEVNULL)
print(result.stderr, end='')
result.check_returncode()
assert [json.loads(line) for line in result.stdout.splitlines()] == expected, result.stdout
trace = result.stderr
adopt = re.findall(r'worker=(\d+) adopted=(\d+) exec=ABC/37 marker=verified', trace)
assert len(adopt) == 4 and len({worker for worker, _ in adopt}) == 4
assert adopt[0][1] == adopt[1][1] and len({pid for _, pid in adopt}) == 3
assert f'worker={adopt[0][0]} reaped SIGKILL' in trace
assert re.findall(r'sandbox DNS svc.ns.svc.cluster.local -> 10.96.0.1:8081 TCP uid=(\w+)', trace) == [
    'u1', 'u1', 'u1', 'u2']
assert trace.count('pid1 marker created') == 1 and trace.count('pid1 marker retained') == 2
assert (state/'claim/marker').read_bytes() == b'u1'
assert not (state/'root').exists() and not (state/'pending').exists()
assert next(state.glob('sha256:*')).read_bytes() == image
leases = []
for line in trace.splitlines():
    if line.startswith('network lease '):
        request, reply = map(json.loads, line.removeprefix('network lease ').split(' -> '))
        leases.append((request['request']['sandbox'], request['request']['op'],
                       request['pid'], reply['code']))
assert leases == [(key, op, int(adopt[index][1]), code) for key, index, op, code in [
    ('u1/1', 0, 'add', 'ok'), ('u1/1', 0, 'add', 'duplicate'), ('u1/1', 0, 'delete', 'ok'),
    ('u1/2', 2, 'add', 'ok'), ('u1/2', 2, 'delete', 'ok'),
    ('u2/1', 3, 'add', 'ok'), ('u2/1', 3, 'delete', 'ok')]], leases
history = [json.loads(f.read_text()) for f in state.glob('exit-*')]
assert len(history) == 3 and all(j['status'] == 37 and j['logs'] == 'ABC' for j in history)
assert {(j['active']['uid'], j['active']['attempt'], str(j['pid'])) for j in history} == {
    ('u1', 1, adopt[0][1]), ('u1', 2, adopt[2][1]), ('u2', 1, adopt[3][1])}
for key, expected_log in [('u2/1', 'ABC'), ('u1/2', 'stale')]:
    assert sp.check_output([exe, 'runtime', 'logs', key], cwd=state, env=env, text=True) == expected_log
assert socket.if_nameindex() == [(1, 'lo')] and inventory() == baseline
print('PASS D+E: one PID across worker SIGKILL, three sandboxes, four live DNS/TCP checks')
print('PASS volume retained, stale attempts fenced, logs archived, links/routes/rules/listeners restored')

# A restart must reconstruct the retired UID fence from the input prefix.
# The newer delivery for u1 follows the saved u2 assignment on disk.
assert (state/'checkpoint').read_bytes() == (state/'journal').read_bytes()
saved = json.loads((state/'checkpoint').read_text())
assert saved['generation'] == 3 and saved['cursor'] == 4
assert sp.check_output([exe, 'runtime', 'resume', 'u2/1@2'], cwd=state, env=env, text=True) == 'stale'
(state/'journal').write_bytes(b'{')
replay = sp.run([exe, 'runtime'], cwd=state, env=env, capture_output=True, text=True,
                stdin=sp.DEVNULL, timeout=15, check=True)
assert [json.loads(line) for line in replay.stdout.splitlines()] == expected[5:]
assert 'stdout=A' not in replay.stderr and len(list(state.glob('exit-*'))) == 3
assert (state/'checkpoint').read_bytes() == (state/'journal').read_bytes()
assert inventory() == baseline
print('PASS checkpoint repaired reader journal and replay fenced retired UID without relaunch')
