"""API-driven reconciliation and real sandbox lifecycle in disposable namespaces."""
import json
import os
from pathlib import Path
import platform
import signal
import socket
import subprocess as sp
import sys
import tempfile
from q_providers import ready_addresses
from clients import ready, stock, watch
from fixtures import PODS, provision, request

if not __debug__ or os.getpid() != 1 or os.readlink('/proc/self/ns/net') == sys.argv[1]:
    raise RuntimeError('disposable namespaces and assertions required')
assert socket.if_nameindex() == [(1, 'lo')]
sp.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
exe = Path('bloodkube').resolve()
target = {'x86_64': 'linux/amd64', 'aarch64': 'linux/arm64'}[platform.machine()]
env = dict(PATH='/absent', HOME='/absent', OPENSSL_MODULES='/absent', OPENSSL_CONF='/absent')
pod = PODS + '/demo-0'
deployments = '/apis/apps/v1/namespaces/ns/deployments'
services = '/api/v1/namespaces/ns/services'
replicas = '/apis/apps/v1/namespaces/ns/replicasets'
slices = '/apis/discovery.k8s.io/v1/namespaces/ns/endpointslices'


def api(*args, **kwargs):
    return request(root, port, *args, **kwargs)


def local():
    return json.loads(sp.check_output([exe, 'kubectl', 'get', 'pod', 'ns/demo-0', str(port)],
                                     env=env, cwd=root, timeout=5))


def revision():
    return int(api('GET', PODS)['metadata']['resourceVersion'])


def one(collection):
    items = api('GET', collection)['items']
    assert len(items) == 1, items
    return items[0]


def uid(obj):
    return obj['metadata']['uid']


def owner(obj):
    ref, = obj['metadata']['ownerReferences']
    assert ref['controller']
    return ref['uid']


def identity():
    journal = json.loads((work/'journal').read_text())
    assert journal['status'] == -1 and journal['logs'] == 'A'
    pid = journal['pid']
    return journal['active']['uid'], pid, os.readlink(f'/proc/{pid}/ns/net'), (work/'claim/marker').stat().st_ino


def create(path, file):
    return stock(root, port, 'create', '--raw', path, '-f', '-', data=Path(file).read_text())


def observe(action, value):
    print("Q_ACTION " + json.dumps(dict(action=action, value=value)), flush=True)


def running():
    pod_uid, pid, namespace, _ = identity()
    actual = local()
    assert uid(actual) == pod_uid
    return dict(pod=pod_uid, container=f"{pid}/{namespace}", node=actual["spec"]["nodeName"])


def addresses():
    return ready_addresses(stock(root, port, 'get', '--raw', slices))


def start_group():
    return sp.Popen([exe, 'start', '--controllers'], cwd=root, env=env, stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0)


def exercise():
    global group, port
    server, port = ready(group, 'server')
    ready(group, 'worker')
    assert revision() == 0
    unsupported = json.loads(Path('deployment.json').read_text())
    unsupported['spec']['replicas'] = 2
    api('POST', deployments, unsupported, code=422)
    unsupported['spec']['replicas'] = 1
    unsupported['spec']['template']['spec']['containers'][0]['image'] = 'unknown'
    api('POST', deployments, unsupported, code=422)
    assert revision() == 0
    claim = work/'claim'
    claim.write_text('not a usable directory')
    app = create(deployments, 'deployment.json')
    pending = one(PODS)
    assert pending['status']['phase'] == 'Pending' and not pending['spec']['nodeName']
    assert not (work/'journal').exists() and not api('GET', slices)['items']
    cuts = os.environ.get("BK_TEST_CUTS") == "1"
    if cuts:
        for marker in ("cut-bind", "cut-ready"):
            (root/"api"/marker).touch(exist_ok=False)
    claim.unlink()
    if cuts:
        after_bind, port = ready(group, "server")
        assert after_bind != server and not (root/"api/cut-bind").exists()
    # No API traffic until the worker starts. The pending queue must retry.
    worker, _ = ready(group, 'worker')
    if cuts:
        after_ready, port = ready(group, "server")
        assert len({server, after_bind, after_ready}) == 3 and not (root/"api/cut-ready").exists()
        server = after_ready
        print("PASS API SIGKILL after binding and readiness WAL syncs", after_bind, after_ready)
    p = one(PODS)
    assert uid(pending) == uid(p)
    assert p['metadata']['resourceVersion'] == str(int(pending['metadata']['resourceVersion']) + 2)
    observe("deployment", owner(p) == uid(one(replicas)))
    print('PASS blocked claim kept Pod Pending, repaired slot scheduled the same UID without API traffic')
    rs = one(replicas)
    assert p['spec']['nodeName'] == 'n1' and p['status']['conditions'][0]['status'] == 'True'
    assert owner(p) == uid(rs) and owner(rs) == uid(app)
    assert one(deployments)['status']['readyReplicas'] == 1
    assert uid(local()) == uid(p) == identity()[0]
    assert not api('GET', slices)['items']
    initial = identity()
    assert (work/'claim/marker').read_text() == uid(p)
    print('PASS API Deployment -> owned ReplicaSet -> bound Pod -> live sandbox', initial)
    with watch(root, port, slices, revision()) as events:
        svc = create(services, 'service.json')
        worker, _ = ready(group, 'worker')
        view = one(slices)
        assert json.loads(events.readline()) == dict(type='ADDED', object=view)
        assert owner(view) == uid(svc) and view['endpoints'][0]['targetRef']['uid'] == uid(p)
        assert identity() == initial
        assert b'10.96.0.1:8081' in sp.check_output(['ss', '-H', '-lnt'])
        assert uid(stock(root, port, 'get', 'endpointslice', 'svc-local', '-n', 'ns', '-o', 'json')) == uid(view)
        assert uid(stock(root, port, 'get', 'pod', 'demo-0', '-n', 'ns', '-o', 'json')) == uid(p)
        observe("service", owner(view) == uid(svc))
        observe("ready", running())
        logs = sp.check_output([exe, 'runtime', 'logs', uid(p)+'/1'], env=env, cwd=work, timeout=5)
        observe("logs", logs == b'A')
        observe("endpoint", addresses())
        observe("write", (work/'claim/marker').read_text())
        print('PASS Service selected the Ready Pod, one EndpointSlice and live sandbox DNS/TCP')
        before = (root/'api/store.wal').read_bytes()
        group.stdin.write(b's')
        new_server, port = ready(group, 'server')
        assert new_server != server and one(slices) == view and identity() == initial
        observe("restart-api", running())
        os.kill(worker, signal.SIGKILL)
        worker, _ = ready(group, 'worker')
        assert identity() == initial and one(PODS) == p and one(replicas) == rs
        assert (root/'api/store.wal').read_bytes() == before
        observe("restart-worker", running())
        print('PASS server relist and worker crash adoption, identical WAL, PID and Pod identity')
    api('DELETE', services+'/svc')
    ready(group, 'worker')
    assert not api('GET', slices)['items'] and identity() == initial
    assert b'10.96.0.1:8081' not in sp.check_output(['ss', '-H', '-lnt'])
    observe("withdraw", addresses())
    create(services, 'service.json')
    ready(group, 'worker')
    assert uid(one(slices)) != uid(view) and identity() == initial
    print('PASS Service withdrawal and recreation without replacing the sandbox')
    api('DELETE', pod, {'preconditions': {'uid': uid(p)}})
    ready(group, 'worker')
    ready(group, 'worker')
    new = one(PODS)
    current = identity()
    assert uid(new) == current[0] != initial[0] and current[1] != initial[1]
    assert current[3] == initial[3] and (work/'claim/marker').read_text() == initial[0]
    assert one(slices)['endpoints'][0]['targetRef']['uid'] == uid(new)
    before = revision()
    api('PUT', pod+'/status', {'metadata': {'name': 'demo-0', 'resourceVersion': new['metadata']['resourceVersion']},
                               'status': {'phase': 'Failed'}}, name='worker', code=403)
    api('DELETE', pod, {'preconditions': {'uid': uid(p)}}, code=409)
    assert revision() == before and identity() == current
    observe("replace", dict(pod=uid(new), marker=(work/'claim/marker').read_text()))
    observe("replacement-endpoint", addresses())
    print('PASS replacement with new UID, retained claim and stale delete fencing', current)
    with watch(root, port, slices, revision()) as events:
        api('DELETE', deployments+'/demo')
        ready(group, 'worker')
        assert json.loads(events.readline())['type'] == 'DELETED'
    for path in (deployments, replicas, PODS, slices):
        assert not api('GET', path)['items']
    assert len(list(work.glob('exit-*'))) == 2 and not (work/'root').exists()
    assert not (root/'assignment').exists() and not (work/'input.json').exists()
    assert socket.if_nameindex() == [(1, 'lo')]
    observe("delete", not addresses() and not api('GET', PODS)['items'])
    print('PASS cascading delete, withdrawal, two exit archives, clean network, no assignment fixtures')
    replacement = create(deployments, 'deployment.json')
    ready(group, 'worker')
    assert owner(one(replicas)) == uid(replacement) != uid(app)
    assert identity()[3] == initial[3]
    # Lose the supervisor while a replacement is serving. As PID 1 of the
    # disposable namespace, reap every adopted child before reopening state.
    before = identity()
    durable = [one(path) for path in (deployments, replicas, PODS, slices)]
    wal = (root/'api/store.wal').read_bytes()
    for attempt in range(3):
        group.kill()
        assert group.wait(timeout=6) == -signal.SIGKILL
        group.stdin.close()
        group.stdout.close()
        try:
            while True:
                os.waitpid(-1, 0)
        except ChildProcessError:
            pass
        assert socket.if_nameindex() == [(1, 'lo')]
        group = start_group()
        _, port = ready(group, 'server')
        ready(group, 'worker')  # initial worker
        ready(group, 'worker')  # routed worker after relist
        restored = identity()
        assert restored[0] == before[0] and restored[1] != before[1]
        assert restored[3] == before[3] and (work/'claim/marker').read_text() == initial[0]
        assert [one(path) for path in (deployments, replicas, PODS, slices)] == durable
        assert (root/'api/store.wal').read_bytes() == wal
        assert uid(local()) == restored[0] and addresses() == ['10.0.0.1']
        # An old UID must never displace the replacement after a restart.
        api('DELETE', pod, {'preconditions': {'uid': uid(p)}}, code=409)
        assert one(PODS) == durable[2] and (root/'api/store.wal').read_bytes() == wal
        before = restored
        print('PASS supervisor loss', attempt + 1, 'stale UID rejected')
    print('PASS cold supervisor recovery preserved WAL, Pod, endpoint and claim')
    obj = one(deployments)
    obj['spec']['replicas'] = 0
    api('PUT', deployments+'/demo', obj)
    ready(group, 'worker')
    assert not api('GET', PODS)['items'] and not api('GET', slices)['items']
    assert one(replicas)['spec']['replicas'] == 0 and one(deployments)['status']['readyReplicas'] == 0
    print('PASS Deployment UID reuse fencing, Service-first creation and scale to zero')



with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    work = root/'workload'
    provision(root)
    for action in ('plan', 'apply', 'apply'):
        decision = sp.check_output([exe, action, 'red', 'n1', 'combined', target],
                                   cwd=root, env=env, text=True, timeout=5)
        if action == 'plan':
            observe("plan", decision.startswith('install ') and not (root/'intent').exists())
        else:
            _, cluster, node, *_ = (root/'identity').read_text().split()
            observe("install", dict(cluster=cluster, node=node))
    group = start_group()
    try:
        exercise()
    finally:
        group.stdin.close()
        assert group.wait(timeout=12) == 0
