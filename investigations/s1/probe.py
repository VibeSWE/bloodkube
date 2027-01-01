"""External supervisor and disposable TLS peer. Only the target gets a blank environment."""
import argparse
import re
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
parser = argparse.ArgumentParser()
parser.add_argument("host", type=Path)
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--host-only", action="store_true")
mode.add_argument("--lifetime-only", action="store_true")
parser.add_argument("--manifest", help="expected OCI manifest digest including sha256 prefix")
options = parser.parse_args()
host = str(options.host.resolve())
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
            assert select.select([p.stdout], [], [], 45)[0], "startup timeout"
            assert p.stdout.readline() == b"ready alpha\n"
            assert identity.read_bytes() == b"alpha"
            print("ready alpha pid", p.pid, "inode", identity.stat().st_ino)
        finally:
            p.kill()
            p.wait(timeout=30)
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


def oci():
    before = identity.stat().st_ino
    run("oci", "beta", code=65)
    assert identity.stat().st_ino == before and not Path("snapshot").exists()
    proc_env = env.copy()
    leaf = os.environ.get("S2_TEST_LEAF") if not options.lifetime_only else None
    if leaf:
        proc_env["S2_TEST_LEAF"] = leaf
    r = sp.run([host, "oci", "alpha"], env=proc_env, timeout=45, capture_output=True, text=True)
    print(r.stderr, end="")
    assert r.returncode == 0 and not r.stdout, r
    lines = r.stderr.splitlines()
    anchor, pid, digest = re.fullmatch(r"anchor=(\d+) probe=(\d+) (sha256:[0-9a-f]{64})", lines[1]).groups()
    assert anchor != pid and (not options.manifest or digest == options.manifest)
    budget = f"budget verified: pid={pid} pids.current=1 pids.max=1"
    assert lines[0] == (budget if leaf else "BLOCKED budget: S2_TEST_LEAF unset")
    workers = re.findall(r"worker=(\d+) request=", r.stderr)
    assert len(set(workers + [anchor, pid])) == 6
    first, stale, fresh, last = workers
    final = f"pod/2|{pid}|ABC|37"
    assert lines[2:] == [
        f"probe={pid} stdout=A",
        f"worker={first} request=pod/2 reply=pod/2|{pid}|A|running",
        f"worker={first} reaped SIGKILL",
        f"probe={pid} stdout=B",
        f"worker={stale} request=pod/1 reply=stale",
        f"worker={fresh} request=pod/2 reply=pod/2|{pid}|AB|running",
        f"probe={pid} stdout=C",
        f"reaped probe={pid} status=37",
        f"worker={last} request=pod/2 reply={final}",
    ]
    assert Path("snapshot").read_text() == final and identity.read_bytes() == b"alpha"
    assert set(Path(".").iterdir()) == {identity, Path("snapshot")}
    print("OCI recovery, exit and cleanup passed")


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
    print("SIGKILL/restart replaced inode, mismatch x2 unchanged (65)")
    if options.host_only:
        print("OCI skipped (--host-only)")
    else:
        oci()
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

if not (options.host_only or options.lifetime_only or os.environ.get("S2_TEST_LEAF")):
    sys.exit(77)
