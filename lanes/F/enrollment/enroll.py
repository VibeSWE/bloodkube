#!/usr/bin/env python3
"""Offline certificate enrollment for lane F. Never part of the runtime binary.

Requires the openssl 3 command. Uses no network and no elevated privilege.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile

USAGE, CONFLICT, PROVIDER, BUSY, DENIED = 64, 65, 70, 75, 77
COMPILER = "0.0.28"  # Identity record format accepted by host.blood.
STORE, CURRENT, PENDING = "credentials", "current", "current.new"
GENERATION = re.compile(r"gen-[0-9a-f]{32}")
LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
SERVICES = {"combined": ("server", "worker"), "server": ("server",), "worker": ("worker",)}
# Every credential path opened by tls.c.
PATHS = ["ca.pem"] + [f"{n}.{s}" for n in ("server", "worker", "admin") for s in ("pem", "key")]


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(ok, code, message):
    if not ok:
        raise Failure(code, message)


def openssl(*args, what):
    # Ignore ambient configuration and trust. Prevent passphrase prompts.
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C", "OPENSSL_CONF": "/dev/null"}
    try:
        p = subprocess.run(["openssl", *map(str, args)], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failure(PROVIDER, f"{what}: openssl unavailable or timed out") from e
    if p.returncode:
        lines = p.stderr.strip().splitlines() or ["no diagnostic"]
        # Verification puts the cause before its generic final line.
        detail = next((x for x in lines if re.match(r"error \d+ at ", x)), lines[-1])
        raise Failure(PROVIDER, f"{what}: {detail}")
    return p.stdout


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private(st):
    return st.st_uid == os.geteuid() and not st.st_mode & 0o077


def private_dir(path, what):
    try:
        st = os.lstat(path)
    except OSError as e:
        raise Failure(BUSY, f"{what} directory unavailable: {path}") from e
    require(stat.S_ISDIR(st.st_mode) and private(st), BUSY,
            f"{what} directory must be a real directory owned by you with mode 0700: {path}")


def regular(path, secret=False):
    try:
        st = os.lstat(path)
    except OSError as e:
        raise Failure(DENIED, f"missing file: {path}") from e
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid(), DENIED,
            f"not a regular file owned by you: {path}")
    require(not secret or private(st), DENIED, f"private key must have mode 0600: {path}")


@contextmanager
def locked(path, exclusive=True):
    """Use fh_lock's directory lock, held shared by every running bk process."""
    private_dir(path, "installation")
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise Failure(BUSY, "installation is in use. Stop bk before changing credentials") from e
        yield
    finally:
        os.close(fd)


def certificate(path):
    """Return canonical PEM and reject bundles or other content in a trust file."""
    regular(path)
    text = Path(path).read_text(encoding="ascii", errors="replace")
    require(text.count("-----BEGIN") == 1 and "-----BEGIN CERTIFICATE-----" in text, DENIED,
            f"expected exactly one certificate: {path}")
    return openssl("x509", "-in", path, what=f"read {path}")


def fingerprint(path):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate(path))).hexdigest()


def extension(path, name):
    return " ".join(openssl("x509", "-in", path, "-noout", "-ext", name, what=f"read {path}").split())


def key_matches(pem, key):
    regular(key, secret=True)
    public = openssl("pkey", "-in", key, "-passin", "pass:", "-pubout", what=f"read {key}")
    require(public == openssl("x509", "-in", pem, "-noout", "-pubkey", what=f"read {pem}"),
            DENIED, f"private key does not match {pem}")


def subject_is(pem, cluster, cn):
    got = openssl("x509", "-in", pem, "-noout", "-subject", "-nameopt", "RFC2253", what=f"read {pem}")
    require(got.strip() == f"subject=CN={cn},O={cluster}", DENIED,
            f"{pem} subject is not {cn} in cluster {cluster}")


def lasts(pem, days, message):
    try:
        openssl("x509", "-in", pem, "-noout", "-checkend", days * 86400, what=pem)
    except Failure as e:
        raise Failure(DENIED, message) from e


def verify(pem, ca, *args):
    try:
        openssl("verify", "-x509_strict", "-check_ss_sig", "-no-CApath", "-no-CAstore",
                "-CAfile", ca, *args, pem, what=f"verify {pem}")
    except Failure as e:
        raise Failure(DENIED, str(e)) from e


def check_ca(pem, cluster):
    certificate(pem)
    subject_is(pem, cluster, "bloodkube-ca")
    require(extension(pem, "basicConstraints").endswith(": critical CA:TRUE, pathlen:0") and
            extension(pem, "keyUsage").endswith(": critical Certificate Sign, CRL Sign"),
            DENIED, f"{pem} is not a constrained bloodkube issuer")
    verify(pem, pem)


def principal(name, node):
    return {"server": f"server:{node}", "worker": f"system:node:{node}", "admin": "admin"}[name]


def check_leaf(root, name, cluster, node):
    pem, server = root/f"{name}.pem", name == "server"
    certificate(pem)
    key_matches(pem, root/f"{name}.key")
    subject_is(pem, cluster, principal(name, node))
    usage = "TLS Web Server Authentication" if server else "TLS Web Client Authentication"
    require(extension(pem, "basicConstraints").endswith(": critical CA:FALSE") and
            extension(pem, "keyUsage").endswith(": critical Digital Signature") and
            extension(pem, "extendedKeyUsage").endswith(f": critical {usage}"),
            DENIED, f"{pem} has the wrong scope")
    host = f"{cluster}.bk.test"
    if server:
        require(extension(pem, "subjectAltName").endswith(f"Name: DNS:{host}"), DENIED,
                f"{pem} does not name only {host}")
        verify(pem, root/"ca.pem", "-purpose", "sslserver", "-verify_hostname", host)
    else:
        verify(pem, root/"ca.pem", "-purpose", "sslclient")


def issue(cluster, cn, key, out, days, extensions, signer=()):
    openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-out", key, what=f"generate {cn} key")
    with tempfile.TemporaryDirectory() as temp:
        config = Path(temp, "config")
        config.write_text("[req]\ndistinguished_name=dn\nstring_mask=utf8only\n[dn]\n[ext]\n"
                          + extensions + "subjectKeyIdentifier=hash\n")
        openssl("req", "-x509", "-new", "-config", config, "-extensions", "ext", "-sha256",
                "-key", key, "-passin", "pass:", "-subj", f"/O={cluster}/CN={cn}", "-days", days,
                "-set_serial", "0x" + "%032x" % (secrets.randbits(126) | 1 << 126),
                *signer, "-out", out, what=f"sign {cn}")


def init_ca(args):
    require(LABEL.fullmatch(args.cluster), USAGE, "invalid cluster name")
    target = args.issuer.absolute()
    require(not os.path.lexists(target), CONFLICT, f"issuer already exists: {target}")
    require(target.parent.is_dir(), BUSY, f"parent directory unavailable: {target.parent}")
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        issue(args.cluster, "bloodkube-ca", stage/"ca.key", stage/"ca.pem", args.days,
              "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n")
        check_ca(stage/"ca.pem", args.cluster)
        key_matches(stage/"ca.pem", stage/"ca.key")
        identity = fingerprint(stage/"ca.pem")
        for path in (stage/"ca.key", stage/"ca.pem", stage):
            sync(path)
        os.rename(stage, target)
        sync(target.parent)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    print(f"issuer created for {args.cluster}: {target}\nissuer sha256 {identity}")


def issuer_cluster(path):
    """Recover the cluster from a valid issuer subject."""
    certificate(path)
    got = openssl("x509", "-in", path, "-noout", "-subject", "-nameopt", "RFC2253", what=f"read {path}")
    match = re.fullmatch(r"subject=CN=bloodkube-ca,O=(.*)", got.strip())
    require(match and LABEL.fullmatch(match[1]), DENIED, f"{path} is not a bloodkube issuer")
    return match[1]


def profile(root, admin):
    """Return cluster, node and required credentials from F's installed state."""
    records = []
    for name in ("intent", "identity"):
        if os.path.lexists(root/name):
            regular(root/name)
            records.append((root/name).read_text(encoding="ascii", errors="replace"))
    if admin:
        require(not records, CONFLICT, "admin credentials need a directory without a node identity")
        return None, "", ("admin",)
    require(len(records) == 2 and records[0] == records[1], CONFLICT,
            "node identity is missing or incomplete. Run bk apply first")
    r = records[0].split(" ")
    require(len(r) == 6 and r[0] == "v0" and LABEL.fullmatch(r[1]) and LABEL.fullmatch(r[2])
            and r[3] in SERVICES and r[4] in ("linux/amd64", "linux/arm64") and r[5] == COMPILER,
            CONFLICT, "node identity is not a supported record")
    for name in SERVICES[r[3]]:
        # X.509 limits common names to 64 characters. F labels may reach 63.
        require(len(principal(name, r[2])) <= 64, CONFLICT,
                f"node name is too long for a {name} certificate")
    return r[1], r[2], SERVICES[r[3]]


def files(names):
    return ["ca.pem"] + [f"{n}.{s}" for n in names for s in ("pem", "key")]


def installed(root, names):
    """Return the current generation or None. Reject paths owned by another workflow."""
    expected = files(names)
    for name in PATHS:
        if not os.path.lexists(root/name):
            continue
        require(name in expected, CONFLICT, f"{name} does not belong to this profile")
        require((root/name).is_symlink() and os.readlink(root/name) == f"{STORE}/{CURRENT}/{name}",
                CONFLICT, f"{name} is not managed by this utility")
    store = root/STORE
    if not os.path.lexists(store):
        return None
    private_dir(store, "credential")
    if not os.path.lexists(store/CURRENT):
        return None
    require((store/CURRENT).is_symlink() and GENERATION.fullmatch(os.readlink(store/CURRENT)),
            CONFLICT, "current credential link is invalid")
    for name in expected:
        require(os.path.lexists(root/name), CONFLICT, f"{name} link is missing")
    current = store/os.readlink(store/CURRENT)
    private_dir(current, "credential")
    return current


def prune(store, keep):
    (store/PENDING).unlink(missing_ok=True)
    stale = [p for p in store.iterdir() if GENERATION.fullmatch(p.name) and p.name != keep]
    if stale:
        # A killed run may not have synced its commit. Power loss could then
        # select the previous generation again, so confirm before deleting it.
        sync(store)
    for path in stale:
        shutil.rmtree(path)


def selected(store, stage):
    """Inspect the commit point itself, including after an interrupt."""
    link = store/CURRENT
    return link.is_symlink() and os.readlink(link) == stage.name


def publish(root, stage, names):
    """Commit a complete generation with one rename."""
    store, links = root/STORE, []
    try:
        # Initial links remain dangling until the generation is committed.
        for name in files(names):
            if not os.path.lexists(root/name):
                os.symlink(f"{STORE}/{CURRENT}/{name}", root/name)
                links.append(root/name)
        sync(root)
        os.symlink(stage.name, store/PENDING)
        os.replace(store/PENDING, store/CURRENT)
    finally:
        if not selected(store, stage):
            for link in links:
                link.unlink()
    try:
        sync(store)
    except OSError as e:
        raise Failure(PROVIDER, "credentials changed but durability is unconfirmed. Run check") from e
    try:
        prune(store, stage.name)
    except OSError:
        print("warning: old credentials were not removed and will be retried", file=sys.stderr)


def provision(args):
    root, issuer = args.directory.absolute(), args.issuer.absolute()
    private_dir(issuer, "issuer")
    a, b = root.resolve(), issuer.resolve()
    require(a != b and a not in b.parents and b not in a.parents, CONFLICT,
            "issuer and installation directories must be separate")
    with locked(root):
        cluster, node, names = profile(root, args.admin)
        ca, key = issuer/"ca.pem", issuer/"ca.key"
        owner = issuer_cluster(ca)
        require(cluster in (None, owner), CONFLICT, f"issuer belongs to cluster {owner}")
        cluster = owner
        check_ca(ca, cluster)
        key_matches(ca, key)
        if args.command == "replace-ca":
            require(fingerprint(ca) == args.sha256, CONFLICT, "issuer does not match --sha256")
        lasts(ca, args.days, "issuer expires before the requested certificate lifetime")
        current = installed(root, names)
        if args.command == "enroll":
            require(current is None, CONFLICT, "already enrolled. Use renew")
        else:
            require(current is not None, CONFLICT, "not enrolled. Use enroll")
            if args.command == "renew":
                require(certificate(current/"ca.pem") == certificate(ca), CONFLICT,
                        "renewal requires the installed issuer")
            elif args.admin:
                # No identity names the cluster here. An expired issuer still does.
                require(issuer_cluster(current/"ca.pem") == cluster, CONFLICT,
                        "installed credentials belong to another cluster")
        store = root/STORE
        created = not store.exists()
        store.mkdir(mode=0o700, exist_ok=True)
        stage = store/("gen-" + secrets.token_hex(16))
        try:
            prune(store, current.name if current else None)
            stage.mkdir(mode=0o700)
            (stage/"ca.pem").write_text(certificate(ca))
            for name in names:
                server = name == "server"
                issue(cluster, principal(name, node), stage/f"{name}.key", stage/f"{name}.pem", args.days,
                      "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                      f"extendedKeyUsage=critical,{'serverAuth' if server else 'clientAuth'}\n"
                      "authorityKeyIdentifier=keyid:always\n"
                      + (f"subjectAltName=DNS:{cluster}.bk.test\n" if server else ""),
                      ("-CA", ca, "-CAkey", key))
            check_ca(stage/"ca.pem", cluster)
            for name in names:
                check_leaf(stage, name, cluster, node)
            for name in files(names):
                sync(stage/name)
            sync(stage)
            publish(root, stage, names)
        finally:
            if not selected(store, stage):
                shutil.rmtree(stage, ignore_errors=True)
                (store/PENDING).unlink(missing_ok=True)
                if created:
                    try:
                        store.rmdir()
                    except OSError:
                        pass
    print(f"{args.command} complete: {cluster} {' '.join(names)}")


def check(args):
    root = args.directory.absolute()
    with locked(root, exclusive=False):
        cluster, node, names = profile(root, args.admin)
        current = installed(root, names)
        require(current is not None, CONFLICT, "not enrolled")
        cluster = cluster or issuer_cluster(current/"ca.pem")
        check_ca(current/"ca.pem", cluster)
        for name in names:
            check_leaf(current, name, cluster, node)
        for name in ("ca", *names):
            pem = current/f"{name}.pem"
            end = openssl("x509", "-in", pem, "-noout", "-enddate", what=f"read {pem}")
            print(f"{name} expires {end.strip().removeprefix('notAfter=')}", flush=True)
        print(f"issuer sha256 {fingerprint(current/'ca.pem')}", flush=True)
        for name in ("ca", *names):
            lasts(current/f"{name}.pem", args.within, f"{name} expires within {args.within} days")


def days(low, high):
    def parse(text):
        if not text.isascii() or not text.isdigit() or not low <= int(text) <= high:
            raise argparse.ArgumentTypeError(f"expected {low} to {high} days")
        return int(text)
    return parse


def digest(text):
    value = text.replace(":", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("expected a SHA-256 certificate fingerprint")
    return value


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"{self.prog}: {message}\n")


def main(argv=None):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("init-ca", help="create an offline issuer")
    p.add_argument("issuer", type=Path)
    p.add_argument("cluster")
    p.add_argument("--days", type=days(1, 3650), default=3650)
    p.set_defaults(run=init_ca)
    for name, text in (("enroll", "install first credentials"), ("renew", "replace keys and certificates"),
                       ("replace-ca", "recover a stopped installation under another issuer")):
        p = commands.add_parser(name, help=text)
        p.add_argument("issuer", type=Path)
        p.add_argument("directory", type=Path)
        p.add_argument("--admin", action="store_true", help="use a separate admin client directory")
        p.add_argument("--days", type=days(1, 397), default=90)
        if name == "replace-ca":
            p.add_argument("--sha256", type=digest, required=True,
                           help="fingerprint printed by init-ca, confirming the issuer to trust")
        p.set_defaults(run=provision)
    p = commands.add_parser("check", help="validate installed credentials")
    p.add_argument("directory", type=Path)
    p.add_argument("--admin", action="store_true")
    p.add_argument("--within", type=days(0, 3650), default=0, metavar="DAYS",
                   help="fail if a certificate expires in this period")
    p.set_defaults(run=check)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        args.run(args)
    except Failure as e:
        print(f"{args.command}: {e}", file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"{args.command}: {e.strerror}: {e.filename or 'filesystem'}", file=sys.stderr)
        return PROVIDER
    return 0


if __name__ == "__main__":
    sys.exit(main())
