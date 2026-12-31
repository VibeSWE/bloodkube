"""External supervisor and disposable TLS peer. Only the target gets a blank environment."""
import os
import platform
import select
import socket
import ssl
import subprocess as sp
import sys
import tempfile
from pathlib import Path

if not __debug__:
    raise RuntimeError("assertions required")
host = str(Path(sys.argv[1]).resolve())
env = {"PATH": "/absent", "HOME": "/absent", "XDG_CACHE_HOME": "/absent",
       "OPENSSL_MODULES": "/absent", "OPENSSL_CONF": "/absent"}


def run(*args, code=0):
    r = sp.run([host, *args], env=env, capture_output=True, timeout=10)
    assert r.returncode == code, (args, r)
    return r


def boot():
    with sp.Popen([host, "start", "alpha"], env=env, stdin=sp.PIPE,
                  stdout=sp.PIPE) as p:
        try:
            assert select.select([p.stdout], [], [], 10)[0], "startup timeout"
            assert p.stdout.readline() == b"ready alpha\n"
            assert identity.read_bytes() == b"alpha"
            print("ready alpha pid", p.pid, "inode", identity.stat().st_ino)
        finally:
            p.kill()
            p.wait(timeout=5)
        assert p.returncode == -9


def tls(mode, code):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(10)
        with sp.Popen([host, mode], env=dict(env, S1_PORT=str(listener.getsockname()[1]))) as p:
            try:
                with listener.accept()[0] as conn:
                    conn.settimeout(5)
                    try:
                        with server.wrap_socket(conn, server_side=True) as peer:
                            assert code == 0 and peer.recv(2) == b"ok"
                            print("trusted", peer.version())
                    except ssl.SSLError as error:
                        assert code != 0, error
                        print("rejected", mode, error.reason, "client exit", code)
                assert p.wait(timeout=10) == code, p.returncode
            finally:
                if p.returncode is None:
                    p.kill()


print(platform.system(), platform.release(), platform.machine(), "PATH HOME cache modules absent")
os.umask(0o077)
with tempfile.TemporaryDirectory() as scratch:
    os.chdir(scratch)
    before, after = run("exec").stdout.decode().splitlines()
    assert before.startswith("before ") and after == before.replace("before", "after")
    print(before, after)
    identity = Path("identity")
    boot()
    with identity.open("rb") as previous:
        boot()
        assert os.fstat(previous.fileno()).st_ino != identity.stat().st_ino
        assert previous.read() == b"alpha"
    saved = identity.stat()
    for _ in range(2):
        assert run("start", "beta", code=65).stderr == b"identity mismatch\n"
        assert identity.read_bytes() == b"alpha" and identity.stat().st_ino == saved.st_ino
    assert list(Path(".").iterdir()) == [identity]
    run("oci", "alpha", code=78)
    print("SIGKILL/restart replaced inode, mismatch x2 unchanged (65), OCI stub (78)")
    for name in ("server", "other"):
        sp.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=" + name, "-addext", "subjectAltName=DNS:localhost",
                "-keyout", name + ".key", "-out", name + ".pem"],
               check=True, timeout=15, stderr=sp.PIPE)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain("server.pem", "server.key")
    Path("trust.pem").write_bytes(Path("server.pem").read_bytes())
    tls("tls", 0)
    tls("wrong-name", 66)
    Path("trust.pem").write_bytes(Path("other.pem").read_bytes())
    tls("tls", 67)
