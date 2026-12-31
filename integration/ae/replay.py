"""Test-only API adapter. The Blood roles own persistence and all network effects."""
import json
from pathlib import Path
import subprocess
import sys

from live import VIP, POD, ask, change, run

EXE = './bloodkube'
SERVICE = 'service/ns/svc'
MEMBER = 'endpoint/ns/svc/u1'
svc = dict(key='ns/svc', deleted=False, headless=False, clusterIP=VIP, port=8081, targetPort=8080)
ready = dict(service='ns/svc', uid='u1', address=POD, state='ready')


def store(op, revision=0, key='', value=None, request='', code='ok'):
    # Each call starts a new process and recovers the actual WAL.
    command = dict(op=op, revision=revision, key=key, request=request,
                   value=json.dumps(value) if value is not None else '')
    result = subprocess.run([EXE, 'store', 'state'], input=json.dumps([command]), text=True,
                            capture_output=True, timeout=10, check=True)
    reply = json.loads(result.stdout)
    assert reply['outcome']['code'] == code, reply
    return reply


def deliver(page, revisions, code='ok'):
    assert [event['revision'] for event in page['events']] == revisions, page
    assert page['cursor'] == revisions[-1]
    for event in page['events']:
        kind = {SERVICE: 'service', MEMBER: 'endpoint'}[event['key']]
        if event['deleted']:
            # A deletion carries the key. Reconstruct identity from the fixture key.
            obj = dict(svc, deleted=True) if kind == 'service' else dict(ready, state='deleted')
        else:
            obj = json.loads(event['value'])
        change(kind, dict(obj, revision=event['revision']), code)
    return page['cursor']


def first_boot(server, client):
    assert store('list')['events'] == []
    store('put', 0, SERVICE, svc, 'create')
    cursor = deliver(store('watch'), [1])
    ask(client, 'dns', False, [VIP])
    ask(client, 'tcp', VIP, 8081, False)
    store('put', 0, MEMBER, ready, 'publish')
    store('put', 0, MEMBER, ready, 'publish', 'duplicate')
    store('put', 0, MEMBER, dict(ready, state='terminating'), 'bad-cas', 'conflict')
    page = store('watch', cursor)
    cursor = deliver(page, [2])
    deliver(page, [2], 'duplicate')
    ask(client, 'tcp', VIP, 8081)
    assert store('watch', cursor)['events'] == []
    store('compact', cursor, request='compact')
    print('A+E watch, CAS conflict, retry, UDP DNS and live forwarding passed')


def restart(server, client):
    # A new network namespace and node have no projection or previous leases.
    ask(client, 'dns', False, [], 'svc.ns.svc.cluster.local', 3)
    expired = store('watch', 1, code='expired')
    assert expired['outcome']['retry'] == 'relist' and not expired['events']
    cursor = deliver(store('list'), [1, 2])
    ask(client, 'dns', True, [VIP])
    ask(client, 'tcp', VIP, 8081)
    store('delete', 2, MEMBER, request='remove')
    cursor = deliver(store('watch', cursor), [3])
    ask(client, 'tcp', VIP, 8081, False)
    ask(client, 'dns', False, [VIP])
    store('delete', 1, SERVICE, request='delete')
    cursor = deliver(store('watch', cursor), [4])
    ask(client, 'dns', True, [], 'svc.ns.svc.cluster.local', 3)
    assert store('list')['events'] == [] and store('watch', cursor)['events'] == []
    print('A+E restart, expired watch, relist, TCP DNS, withdrawal and deletion passed')


if __name__ == '__main__':
    phase = sys.argv[2]
    if phase == 'first':
        Path('state').mkdir(mode=0o700)
    run([EXE, 'network'], {'first': first_boot, 'restart': restart}[phase])
