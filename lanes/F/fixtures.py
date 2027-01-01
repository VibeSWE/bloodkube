"""Disposable test issuer for F and the integrated supervisor suite."""
from pathlib import Path
import subprocess
import tempfile


def provision(root):
    # Test-only issuer. CA private key stays outside the installed directory.
    with tempfile.TemporaryDirectory() as temp:
        def issue(*args):
            subprocess.run(["openssl", *args], cwd=temp, check=True, capture_output=True)
        issue("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
              "-noenc", "-days", "1", "-subj", "/CN=fixture", "-keyout", "ca.key",
              "-addext", "basicConstraints=critical,CA:TRUE", "-out", root/"ca.pem")
        for name, cn, org, purpose in [
                ("server", "server:n1", "red", "serverAuth"),
                ("admin", "admin", "red", "clientAuth"),
                ("other", "system:node:n2", "red", "clientAuth"),
                ("worker", "system:node:n1", "red", "clientAuth"),
                ("foreign", "system:node:n1", "blue", "clientAuth")]:
            issue("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                  "-noenc", "-subj", f"/O={org}/CN={cn}", "-keyout", root/(name+".key"),
                  "-out", "leaf.csr")
            Path(temp, "ext").write_text("basicConstraints=critical,CA:FALSE\n"
                f"extendedKeyUsage=critical,{purpose}\nsubjectAltName=DNS:red.bk.test\n")
            issue("x509", "-req", "-in", "leaf.csr", "-CA", root/"ca.pem", "-CAkey",
                  "ca.key", "-days", "1", "-extfile", "ext", "-out", root/(name+".pem"))


PODS = '/api/v1/namespaces/ns/pods'


def connect(root, port, name="admin"):
    import socket
    import ssl
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(root/"ca.pem")
    ctx.load_cert_chain(root/(name+".pem"), root/(name+".key"))
    raw = socket.create_connection(("127.0.0.1", port), timeout=5)
    return ctx.wrap_socket(raw, server_hostname="red.bk.test")


def request(root, port, method, path, body=None, *, name='admin', code=200, headers=None):
    import http.client
    from contextlib import closing
    import json
    with connect(root, port, name) as client:
        conn = http.client.HTTPConnection('red.bk.test')
        conn.sock = client
        with closing(conn):
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {'Content-Type': 'application/json', **(headers or {})})
            with conn.getresponse() as response:
                data = response.read()
                assert response.status == code, (method, path, response.status, data)
                return json.loads(data)


def seed(root, port, node='n1'):
    return request(root, port, 'POST', PODS,
                   {'metadata': {'name': 'p'}, 'spec': {'nodeName': node}}, code=201)
