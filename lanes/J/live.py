"""Disposable issuer and a separate worker directory, inside run.sh's netns."""
from contextlib import contextmanager
from pathlib import Path
import base64
import hashlib
import json
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

bk = Path(sys.argv[1]).resolve()
endpoint = ("--test-link", "6444")


def run(directory, *args, fail=False):
    result = subprocess.run([bk, *args], cwd=directory, capture_output=True, text=True, timeout=8)
    assert result.returncode in ((64, 65, 70) if fail else (0,)), (args, result)
    return result.stdout.strip()


def fixture(root):
    issuer, worker = root/"n1", root/"n2"
    issuer.mkdir()
    worker.mkdir()

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=issuer, check=True, capture_output=True)

    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-noenc", "-days", "1", "-subj", "/CN=fixture", "-keyout", "ca.key",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash", "-addext", "basicConstraints=critical,CA:TRUE", "-out", "ca.pem")
    openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-noenc", "-subj", "/O=red/CN=server:n1", "-keyout", "server.key",
            "-out", "leaf.csr")
    (issuer/"ext").write_text("basicConstraints=critical,CA:FALSE\n"
                            "authorityKeyIdentifier=keyid:always\nextendedKeyUsage=critical,serverAuth\nsubjectAltName=DNS:red.bk.test\n")
    openssl("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-days", "1", "-extfile", "ext", "-out", "server.pem")
    shutil.copy(issuer/"ca.pem", worker)
    (issuer/"voters").write_text("n1")
    (issuer/"assignment").write_text("ns/p uid2 n2")
    (issuer/"log").write_text("first\nsecond\n")
    return issuer, worker


@contextmanager
def server(issuer, ep=endpoint):
    p = subprocess.Popen([bk, "serve", *ep], cwd=issuer, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "ready\n"
        yield
        assert p.poll() is None
    finally:
        p.kill()
        p.wait()


def lose_reply(worker, *args):
    # Relay the TLS 1.3 server handshake. After the client's second flight,
    # discard server records. No decryption or changes to the executable.
    with socket.create_server(("127.0.0.1", 6446)) as listener:
        listener.settimeout(6)
        def proxy():
            import select
            with listener.accept()[0] as client, socket.create_connection(("127.0.0.1", 6445)) as upstream:
                replied = discard = False
                while True:
                    for src in select.select([client, upstream], [], [], 6)[0]:
                        data = src.recv(65536)
                        if not data:
                            return
                        if src is client:
                            discard = replied
                            upstream.sendall(data)
                        elif not discard:
                            replied = True
                            client.sendall(data)
        thread = threading.Thread(target=proxy, daemon=True)
        thread.start()
        run(worker, args[0], "--loopback", "6446", *args[1:], fail=True)
        thread.join(7)
        assert not thread.is_alive()


def snapshot(path):
    return {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}


def peers(issuer):
    result = [json.loads(line) for line in run(issuer, "peers").splitlines()]
    for i, row in enumerate(result, 1):
        key = row["wgPublicKey"]
        assert len(base64.b64decode(key, validate=True)) == 32
        assert row == dict(v=1, cluster="red", node=f"n{i}", role="combined" if i == 1 else "worker",
                           address=f"192.0.2.{i}", generation=row["generation"], state=row["state"],
                           wgPublicKey=key)
        assert isinstance(row["generation"], int) and row["generation"] > 0
    return result


def deny_unproven(worker, request):
    # A copy of the complete public request still lacks both session signatures.
    ctx = ssl.create_default_context(cafile=worker/"ca.pem")
    with socket.create_connection(("192.0.2.1", 6444), timeout=4,
                                  source_address=("192.0.2.2", 0)) as sock:
        with ctx.wrap_socket(sock, server_hostname="red.bk.test") as tls:
            tls.sendall(request + b"\n" + bytes(128))
            assert tls.recv(100) == b"denied"


def check_purposes(worker, root):
    _, client, serving = (worker/"credentials").read_text().split()
    for name, leaf, purpose in [("worker", client, "sslclient"), ("serving", serving, "sslserver")]:
        path = root/(name+".pem")
        path.write_text(ssl.DER_cert_to_PEM_cert(base64.b64decode(leaf)))
        for usage in ("sslclient", "sslserver"):
            verify = subprocess.run(["openssl", "verify", "-x509_strict", "-CAfile", worker/"ca.pem",
                                     "-purpose", usage, path], capture_output=True)
            assert (verify.returncode == 0) == (purpose == usage)
    wrong = root/"wrong-purpose"
    shutil.copytree(worker, wrong)
    shutil.copy(worker/"serving.key", wrong/"worker.key")
    (wrong/"credentials").write_text(f"1 {serving} {client}")
    run(wrong, "get", *endpoint, "n2", fail=True)
    run(worker, "serve", "--loopback", "6450", fail=True)
    run(worker, "invite", "worker", fail=True)


def apply_peer(current, incoming):
    # Reference consumer only. N owns the real table.
    assert current["node"] == incoming["node"]
    if incoming["generation"] <= current["generation"]:
        return current
    return incoming


def scenario(root):
    issuer, worker = fixture(root)
    run(issuer, "serve", fail=True)
    run(issuer, "invite", "server", fail=True)
    invitation, pin = run(issuer, "invite", "worker").split()
    assert pin == hashlib.sha256(ssl.PEM_cert_to_DER_cert((worker/"ca.pem").read_text())).hexdigest()
    assert run(issuer, "invite", "worker") == f"{invitation} {pin}"
    initial = peers(issuer)
    assert len(initial) == 1
    join = (invitation, pin, "red", "n2", "worker")
    run(worker, "join", *endpoint, invitation, "0"*64, *join[2:], fail=True)
    assert set(snapshot(worker)) == {"ca.pem"}
    run(worker, "join", *endpoint, *join, fail=True)
    local = snapshot(worker)
    assert set(local) == {"ca.pem", "request", "worker.key", "serving.key", "wg.key"}
    assert all((worker/k).stat().st_mode & 0o777 == 0o600 for k in local if k.endswith(".key"))
    rid = hashlib.sha256(local["request"]).hexdigest()
    with server(issuer):
        deny_unproven(worker, local["request"])
        assert not (issuer/"pending").exists()
        assert run(worker, "join", *endpoint, *join) == f"pending {rid}"
        assert run(issuer, "pending") == f"{rid} {local['request'].decode()}"
        assert not (issuer/"issued").exists()
        run(issuer, "approve", invitation, "60", fail=True)
        run(worker, "get", *endpoint, "n2", fail=True)
    with server(issuer):
        assert run(worker, "join", *endpoint, *join) == f"pending {rid}"
        assert snapshot(worker) == local
        for bad in [("red","n1","worker"), ("blue","n2","worker"), ("red","n2","server")]:
            run(worker, "join", *endpoint, invitation, pin, *bad, fail=True)
        run(issuer, "approve", rid, "300")
        grant = snapshot(issuer)
        assert "approval" in grant and "issued" not in grant
        run(issuer, "approve", rid, "600")
        assert snapshot(issuer) == grant
        for name in ["worker.key", "serving.key", "wg.key"]:
            other = root/name
            shutil.copytree(worker, other)
            (other/"request").unlink()
            (other/name).unlink()
            run(other, "join", *endpoint, *join, fail=True)
            assert (other/name).read_bytes() != local[name] and snapshot(issuer) == grant
    with server(issuer, ("--loopback", "6445")):
        lose_reply(worker, "join", *join)
        issued = snapshot(issuer)
        assert "issued" in issued and snapshot(worker) == local
    with server(issuer):
        for _ in range(2):
            assert run(worker, "join", *endpoint, *join) == "worker n2 generation 1"
            assert snapshot(issuer) == issued
        check_purposes(worker, root)
        deny_unproven(worker, local["request"])
        first = peers(issuer)
        assert first == peers(issuer) and first[:1] == initial and len(first) == 2
        assert first[1]["wgPublicKey"] == local["request"].decode().split()[-1]
        assert first[0]["wgPublicKey"] != first[1]["wgPublicKey"]
        assert run(worker, "get", *endpoint, "n2") == "ok ns/p uid2 n2"
        assert run(worker, "logs", *endpoint, "n2") == "ok\nfirst\nsecond\nend"
        for op in ["get", "logs", "renew", "leave"]:
            run(worker, op, *endpoint, "n1", fail=True)
        run(worker, "server", *endpoint, "n2", fail=True)
        (issuer/"assignment").write_text("ns/p uid1 n1")
        run(worker, "get", *endpoint, "n2", fail=True)
        (issuer/"assignment").write_text("ns/p uid2 n2")
    old = snapshot(worker)
    old_inode = (worker/"credentials").stat().st_ino
    stale = root/"stale"
    shutil.copytree(worker, stale)
    with server(issuer, ("--loopback", "6445")):
        lose_reply(worker, "renew", "n2")
        renewed = snapshot(issuer)
        assert renewed["issued"] != issued["issued"] and snapshot(worker) == old
    with server(issuer):
        assert run(worker, "renew", *endpoint, "n2") == "worker n2 generation 2"
        assert snapshot(issuer) == renewed
        new = snapshot(worker)
        assert (worker/"credentials").stat().st_ino != old_inode
        assert all(new[k] == v for k,v in local.items())
        for a,b in zip(old["credentials"].split(), new["credentials"].split()):
            assert a != b
        run(stale, "get", *endpoint, "n2", fail=True)
        assert run(worker, "logs", *endpoint, "n2") == "ok\nfirst\nsecond\nend"
        second = peers(issuer)
        assert second[1] == dict(first[1], generation=2)
        assert apply_peer(second[1], first[1]) == second[1]
        run(stale, "renew", *endpoint, "n2")
        assert snapshot(stale) == new and peers(issuer) == second
        assert run(worker, "leave", *endpoint, "n2") == "left"
        run(issuer, "revoke", rid)
        tombstone = peers(issuer)[1]
        assert tombstone == dict(second[1], generation=3, state="revoked")
        assert apply_peer(tombstone, second[1]) == tombstone
    with server(issuer):
        for args in [("get","n2"), ("renew","n2"), ("join",*join)]:
            run(worker, args[0], *endpoint, *args[1:], fail=True)
    assert (issuer/"voters").read_text() == "n1" and not (worker/"voters").exists()
    assert not (worker/"ca.key").exists()
    print("PASS pinned join, restart, proof binding, lost issuance and renewal, scope, logs, leave")


def expiry_and_revoke(root, expire):
    issuer, worker = fixture(root)
    invitation, pin = run(issuer, "invite", "worker").split()
    join = ("join", *endpoint, invitation, pin, "red", "n2", "worker")
    with server(issuer):
        _, rid = run(worker, *join).split()
        run(issuer, "approve", rid, "1" if expire else "60")
        if expire:
            time.sleep(1.1)
            run(worker, *join, fail=True)
            run(issuer, "approve", rid, "60", fail=True)
            assert not (issuer/"issued").exists() and len(peers(issuer)) == 1
        else:
            run(worker, *join)
            run(issuer, "revoke", rid)
            revoked = peers(issuer)
            run(issuer, "revoke", rid)
            assert revoked == peers(issuer) and revoked[1]["state"] == "revoked"
            run(worker, "get", *endpoint, "n2", fail=True)
            run(worker, *join, fail=True)
    print("PASS", "expired approval" if expire else "operator revocation")


for expire in (True, False):
    with tempfile.TemporaryDirectory() as tmp:
        expiry_and_revoke(Path(tmp), expire)
with tempfile.TemporaryDirectory() as tmp:
    scenario(Path(tmp))
