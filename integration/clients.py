"""Clients for the isolated I1 and I2 suites. Never use an ambient kubeconfig."""
import http.client
import json
import os
import select
import subprocess as sp
from contextlib import contextmanager
from fixtures import connect


def ready(group, role):
    assert select.select([group.stdout], [], [], 6)[0]
    fields = group.stdout.readline().decode().split()
    assert fields[:2] == ['ready', role], (fields, group.poll())
    print(*fields)
    return tuple(map(int, fields[2:]))


def kubectl(root, port, *args):
    return ['kubectl', '--kubeconfig=/dev/null', f'--server=https://127.0.0.1:{port}',
           '--tls-server-name=red.bk.test', f'--certificate-authority={root}/ca.pem',
           f'--client-certificate={root}/admin.pem', f'--client-key={root}/admin.key',
           f'--cache-dir={root}/cache', '--request-timeout=5s', *args]


def stock_env(root):
    return dict(HOME=str(root), PATH=os.environ['PATH'])


def stock(root, port, *args, data=None):
    out = sp.run(kubectl(root, port, *args), cwd=root, env=stock_env(root),
                 capture_output=True, text=True, timeout=10, input=data)
    assert out.returncode == 0, (args, out.stderr, out.stdout)
    return json.loads(out.stdout)


@contextmanager
def watch(root, port, path, rv, media='application/json'):
    with connect(root, port) as client:
        client.sendall((f'GET {path}?watch=1&resourceVersion={rv} HTTP/1.1\r\n'
                        f'Host: red.bk.test\r\nAccept: {media}\r\n\r\n').encode())
        with http.client.HTTPResponse(client) as stream:
            stream.begin()
            assert stream.status == 200 and stream.getheader('Content-Type').startswith(media)
            yield stream
