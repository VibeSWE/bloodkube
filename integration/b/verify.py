"""I2. Observe one supervised binary through mTLS, both CLIs and the WAL."""
import http.client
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
from contextlib import contextmanager
from fixtures import PODS, connect, provision, request

if not __debug__ or os.getpid() != 1 or os.readlink('/proc/self/ns/net') == sys.argv[1]:
    raise RuntimeError('disposable namespaces and assertions required')
assert socket.if_nameindex() == [(1, 'lo')]
sp.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
exe = Path('bloodkube').resolve()
target = {'x86_64': 'linux/amd64', 'aarch64': 'linux/arm64'}[platform.machine()]
env = dict(PATH='/absent', HOME='/absent', OPENSSL_MODULES='/absent', OPENSSL_CONF='/absent')
pod = PODS + '/p'
deployments = '/apis/apps/v1/namespaces/ns/deployments'
proto = 'application/vnd.kubernetes.protobuf'


def ready(role):
    assert select.select([group.stdout], [], [], 6)[0]
    fields = group.stdout.readline().decode().split()
    assert fields[:2] == ['ready', role], (fields, group.poll())
    return tuple(map(int, fields[2:]))


def api(*args, **kwargs):
    return request(root, port, *args, **kwargs)


def local():
    return json.loads(sp.check_output([exe, 'kubectl', 'get', 'pod', 'ns/p', str(port)],
                                     env=env, cwd=root, timeout=5))


def kubectl(*args):
    return ['kubectl', '--kubeconfig=/dev/null', f'--server=https://127.0.0.1:{port}',
           '--tls-server-name=red.bk.test', f'--certificate-authority={root}/ca.pem',
           f'--client-certificate={root}/admin.pem', f'--client-key={root}/admin.key',
           f'--cache-dir={root}/cache', '--request-timeout=5s', *args]


def stock(*args, data=None):
    out = sp.run(kubectl(*args), cwd=root, env=stock_env,
                 capture_output=True, text=True, timeout=10, input=data)
    assert out.returncode == 0, (args, out.stderr, out.stdout)
    return json.loads(out.stdout)


@contextmanager
def watch(rv, media='application/json'):
    with connect(root, port) as client:
        client.sendall((f'GET {PODS}?watch=1&resourceVersion={rv} HTTP/1.1\r\n'
                        f'Host: red.bk.test\r\nAccept: {media}\r\n\r\n').encode())
        with http.client.HTTPResponse(client) as stream:
            stream.begin()
            assert stream.status == 200 and stream.getheader('Content-Type').startswith(media)
            yield stream


def check(stream, action, rv):
    event = json.loads(stream.readline())
    assert event['type'] == action and event['object']['metadata']['resourceVersion'] == str(rv), event
    return event['object']


def revision():
    return int(api('GET', PODS)['metadata']['resourceVersion'])


def exercise():
    global port
    server, port = ready('server')
    worker, _ = ready('worker')
    wal = root/'api/store.wal'
    assert revision() == 0
    doc = dict(apiVersion='v1', kind='Pod', metadata=dict(name='p', namespace='ns'))
    obj = stock('create', '--raw', PODS, '-f', '-', data=json.dumps(doc))
    assert obj['metadata']['uid'] == 'u1'
    api('POST', pod+'/binding', {'metadata': {'name': 'p', 'uid': 'u1'},
                               'target': {'kind': 'Node', 'name': 'n1'}}, code=201)
    assert local()['spec']['nodeName'] == 'n1'
    obj = stock('get', 'pod', 'p', '-n', 'ns', '-o', 'json')
    assert obj['metadata']['resourceVersion'] == '2' and obj['spec']['nodeName'] == 'n1'
    print('PASS stock kubectl create, discovery and typed GET plus built-in worker GET over mTLS')
    status = {'metadata': {'name': 'p', 'resourceVersion': '2'}, 'status': {'phase': 'Running'}}
    before = wal.read_bytes()
    api('PUT', pod+'/status', status, name='other', code=403,
        headers={'Impersonate-User': 'admin', 'X-Remote-User': 'admin'})
    api('DELETE', pod, name='worker', code=403)
    api('POST', PODS+'?dryRun=All', doc, code=400)
    with connect(root, port) as client:
        client.sendall((f'DELETE {pod} HTTP/1.1\r\nHost: red.bk.test\r\n'
                        'Content-Length: 0\r\nTransfer-Encoding: chunked\r\n\r\n').encode())
        assert client.recv(1024).startswith(b'HTTP/1.1 400 ')
    assert revision() == 2 and before == wal.read_bytes()
    with watch(2) as live, watch(2, proto) as binary:
        api('PUT', pod+'/status', status, name='worker')
        assert check(live, 'MODIFIED', 3)['status']['phase'] == 'Running'
        size = int.from_bytes(binary.read(4), 'big')
        assert 0 < size < 4096 and b'MODIFIED' in binary.read(size)
        before = wal.read_bytes()
        assert api('PUT', pod+'/status', status, code=409)['reason'] == 'Conflict'
        assert revision() == 3 and before == wal.read_bytes()
        os.kill(server, signal.SIGKILL)
        replacement, port = ready('server')
        assert replacement != server and Path(f'/proc/{worker}').exists()
        assert not live.readline()
    print('PASS live JSON and Protobuf watches, 403 and 409 preserve WAL bytes and revision')
    assert local()['status']['phase'] == 'Running'
    api('DELETE', pod, {'preconditions': {'uid': 'u1'}})
    api('GET', pod, name='worker', code=403)
    group.stdin.write(b's')
    _, port = ready('server')
    # Resume at the live watch checkpoint using the stock client.
    cmd = kubectl('get', '--raw', PODS+'?watch=1&resourceVersion=3')
    with sp.Popen(cmd, cwd=root, env=stock_env, stdout=sp.PIPE, bufsize=0) as client:
        try:
            assert select.select([client.stdout], [], [], 4)[0]
            assert check(client.stdout, 'DELETED', 4)['metadata']['uid'] == 'u1'
        finally:
            client.terminate()
    with watch(2) as resumed:
        assert check(resumed, 'MODIFIED', 3)['metadata']['uid'] == 'u1'
        assert check(resumed, 'DELETED', 4)['metadata']['uid'] == 'u1'
        assert api('POST', PODS, doc, code=201)['metadata']['uid'] == 'u5'
        assert check(resumed, 'ADDED', 5)['metadata']['uid'] == 'u5'
    print('PASS server crash recovery, stock kubectl resume at 3, replay and live delivery through 5')
    deploy = {'metadata': {'name': 'd'}, 'spec': {'replicas': 130}}
    api('POST', deployments, deploy, code=201)
    for rv in range(6, 71):
        deploy['metadata']['resourceVersion'] = str(rv)
        api('PUT', deployments+'/d', deploy)
    group.stdin.write(b's')
    _, port = ready('server')
    assert revision() == 71
    assert api('GET', PODS+'?watch=true&resourceVersion=5', code=410)['reason'] == 'Expired'
    assert stock('get', 'pods', '-n', 'ns', '-o', 'json')['items'][0]['metadata']['uid'] == 'u5'
    assert stock('get', 'deployment', 'd', '-n', 'ns', '-o', 'json')['spec']['replicas'] == 130
    with watch(7) as stream:
        api('DELETE', pod)
        check(stream, 'DELETED', 72)
    assert revision() == 72
    print('PASS 64-event retention, 410, relist, old live row, namespace/kind filtering, next revision 72')


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    stock_env = dict(HOME=str(root), PATH=os.environ['PATH'])
    provision(root)
    sp.run([exe, 'apply', 'red', 'n1', 'combined', target], cwd=root, env=env, check=True)
    group = sp.Popen([exe, 'start'], cwd=root, env=env, stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0)
    try:
        exercise()
    finally:
        group.stdin.close()
        assert group.wait(timeout=8) == 0
