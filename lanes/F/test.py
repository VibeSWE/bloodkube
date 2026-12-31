"""All state and credentials are disposable fixtures."""
import json
import os
import select
import signal
import socket
import ssl
from contextlib import contextmanager
import subprocess
import sys
import tempfile
from pathlib import Path

binary = sys.argv[1]
pack = Path("../../investigations/s3").resolve()


def run(root, *args, code=0):
    p = subprocess.run([binary, *args], cwd=root, capture_output=True, timeout=5)
    assert p.returncode == code, (args, p)
    return p.stdout.decode().strip()


def rows(name, side="inputs"):
    return json.loads((pack / side / (name + ".json")).read_text())


def snapshot(root):
    return {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
            for p in root.iterdir()}


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    results = []
    for i, b in enumerate(rows("build")):
        assert b["compiler"] == "0.0.28"
        args = b["cluster"], "n1", b["role"], b["target"]
        before = snapshot(root)
        rc = 65 if i == 2 else 0
        plan = run(root, "plan", *args, code=rc)
        assert before == snapshot(root)
        out = run(root, "apply", *args, code=rc)
        assert out == plan
        if i:
            assert before == snapshot(root)
        saved = (root / "identity").read_text().split()[1]
        status = "clusterMismatch" if rc else "duplicate" if out.startswith("duplicate ") else "ok"
        results.append(dict(code=status, value=saved, effect=out if status == "ok" else "", retry="none"))
    assert dict(version=0, results=results) == rows("build", "golden")
    # Fixture cut just after the first durable write.
    identity = root / "identity"
    identity.unlink()
    run(root, "status", code=65)
    run(root, "start", code=65)
    run(root, "apply", *args, code=65)
    assert not identity.exists()
    run(root, "apply", "red", *args[1:])
    assert identity.read_bytes() == (root / "intent").read_bytes()
    identity.write_text("torn")
    run(root, "apply", "red", *args[1:], code=65)
    assert identity.read_text() == "torn"
    print("F1 build v0 3/3, read-only plan, recovery and corruption passed")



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
                ("worker", "system:node:n1", "red", "clientAuth"),
                ("foreign", "system:node:n1", "blue", "clientAuth")]:
            issue("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                  "-noenc", "-subj", f"/O={org}/CN={cn}", "-keyout", root/(name+".key"),
                  "-out", "leaf.csr")
            Path(temp, "ext").write_text("basicConstraints=critical,CA:FALSE\n"
                f"extendedKeyUsage=critical,{purpose}\nsubjectAltName=DNS:red.bk.test\n")
            issue("x509", "-req", "-in", "leaf.csr", "-CA", root/"ca.pem", "-CAkey",
                  "ca.key", "-days", "1", "-extfile", "ext", "-out", root/(name+".pem"))


def ready(p, role):
    assert select.select([p.stdout], [], [], 7)[0], "readiness timeout"
    line = p.stdout.readline().decode().split()
    assert line[:2] == ["ready", role], (line, p.poll())
    return tuple(map(int, line[2:]))


@contextmanager
def group(root):
    p = subprocess.Popen([binary, "start"], cwd=root, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, bufsize=0)
    try:
        yield p
    finally:
        if p.poll() is None:
            p.stdin.close()
            try:
                assert p.wait(5) == 0
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                raise


def fetch(root, port, name="worker", host="red.bk.test", trust=True):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if trust:
        ctx.load_verify_locations(root/"ca.pem")
    if name:
        ctx.load_cert_chain(root/(name+".pem"), root/(name+".key"))
    with socket.create_connection(("127.0.0.1", port), timeout=4) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as client:
            client.sendall(b"GET /api/v1/namespaces/ns/pods/p HTTP/1.1\r\nHost: red.bk.test\r\n\r\n")
            return client.recv(4096)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    provision(root)
    run(root, "apply", "red", "n1", "server", "linux/arm64")
    run(root, "service", "worker", code=77)
    with group(root) as p:
        pid, port = ready(p, "server")
        p.stdin.write(b"w")
        assert not select.select([p.stdout], [], [], .25)[0]
        assert Path(f"/proc/{p.pid}/task/{p.pid}/children").read_text().split() == [str(pid)]
        run(root, "service", "server", code=75)
        results = []
        for a in rows("auth"):
            assert a["principal"] == "system:node:n1" and a["key"] == "ns/p" and a["verb"] == "get"
            (root/"assignment").write_text(" ".join(a[k] for k in ("key", "uid", "assigned")))
            data = fetch(root, port)
            if data.startswith(b"HTTP/1.1 200 "):
                uid = json.loads(data.split(b"\r\n\r\n")[1])["metadata"]["uid"]
                status = "allow"
            else:
                assert data.startswith(b"HTTP/1.1 403 "), data
                status, uid = "denied", a["uid"]
            results.append(dict(code=status, value=uid, effect="", retry="none"))
        assert dict(version=0, results=results) == rows("auth", "golden")
        for opts in [dict(host="blue.bk.test"), dict(trust=False), dict(name=""),
                     dict(name="server"), dict(name="foreign")]:
            try:
                assert not fetch(root, port, **opts), opts
            except (ssl.SSLError, ConnectionResetError):
                pass
        assert fetch(root, port).startswith(b"HTTP/1.1 403 ")
    for suffix in ("key", "pem"):
        (root/f"server.{suffix}").write_bytes((root/f"worker.{suffix}").read_bytes())
    run(root, "service", "server", code=77)
    print("F2 auth v0 3/3, server isolation, mTLS rejection and substitution passed")

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    provision(root)
    args = "red", "n1", "combined", "linux/arm64"
    run(root, "apply", *args)
    run(root, "apply", "red", "n2", *args[2:], code=65)
    run(root, "apply", "red", "n1", "worker", args[-1], code=65)
    assert "worker stopped" in run(root, "status")
    assert "credentials ok" in run(root, "doctor")
    (root/"assignment").write_text("ns/p u1 n1")
    saved = snapshot(root)
    with group(root) as p:
        server, port = ready(p, "server")
        worker, _ = ready(p, "worker")
        assert run(root, "status").endswith("server running\nworker running")
        assert run(root, "apply", *args) == "duplicate red"
        run(root, "apply", "blue", *args[1:], code=65)
        assert saved == snapshot(root)
        get = "kubectl", "get", "pod"
        assert json.loads(run(root, *get, "ns/p", str(port)))["metadata"]["uid"] == "u1"
        run(root, *get, "ns/q", str(port), code=77)
        run(root, *get, "ns/p", "0", code=64)
        key = root/"server.key"
        key.rename(root/"held")
        run(root, "doctor", code=77)
        p.stdin.write(b"sw")
        replacement, _ = ready(p, "worker")
        assert replacement != worker and not Path(f"/proc/{worker}").exists()
        assert fetch(root, port).startswith(b"HTTP/1.1 200 ")
        (root/"held").rename(key)
        os.kill(server, signal.SIGSTOP)
        p.stdin.write(b"s")
        new_server, port = ready(p, "server")
        assert new_server != server and not Path(f"/proc/{server}").exists()
        os.kill(replacement, signal.SIGKILL)
        adopted, _ = ready(p, "worker")
        assert adopted != replacement
        assert json.loads(run(root, *get, "ns/p", str(port)))["kind"] == "Pod"
    assert run(root, "status").endswith("server stopped\nworker stopped")
    assert saved == snapshot(root)
    with group(root) as p:
        ready(p, "server")
        ready(p, "worker")
    assert saved == snapshot(root)
    print("F3 local GET, status, doctor, preflight, targeted restart and crash recovery passed")

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    provision(root)
    run(root, "apply", "red", "n1", "worker", "linux/arm64")
    run(root, "service", "server", code=77)
    with group(root) as p:
        worker, _ = ready(p, "worker")
        for _ in range(3):
            os.kill(worker, signal.SIGKILL)
            worker, _ = ready(p, "worker")
        os.kill(worker, signal.SIGKILL)
        assert p.wait(5) == 70
    print("Worker-only role and crash budget passed")
