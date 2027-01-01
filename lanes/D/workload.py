"""Integration tests for arbitrary OCI workloads in managed Pods.

Run from the runner's temporary directory, next to the built ./worker. Every
case has its own state directory, manager and delegated cgroup scope.
Synchronization uses FIFOs on the Pod's claim, pidfds and inotify.
"""
import ctypes
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import select
import signal
import subprocess
import sys
import tarfile
import time
import uuid

SEGMENT_BYTES, SEGMENTS = 4096, 4
CAPACITY = SEGMENT_BYTES * SEGMENTS
BURST_BYTES = 2 * 1024 * 1024
TEST_SECONDS = 20
BASE = Path.cwd()
WORKER = BASE / "worker"
IMAGES = BASE / "workload-images"

APP = r"""
#define _GNU_SOURCE
#include <err.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

extern char **environ;

static void all(int fd, const void *data, size_t n) {
    for (const char *p = data; n;) {
        ssize_t did = write(fd, p, n);
        if (did <= 0) err(90, "write");
        p += did;
        n -= did;
    }
}

static void gate(void) {
    char c;
    int fd = open("/data/gate", O_RDONLY);
    if (fd < 0 || read(fd, &c, 1) != 1) err(91, "gate");
    close(fd);
}

static void show(const char *path) {
    char buf[256];
    struct stat st;
    if (lstat(path, &st) < 0) {
        printf("file:%s=absent\n", path);
        return;
    }
    if (S_ISLNK(st.st_mode)) {
        ssize_t n = readlink(path, buf, sizeof buf);
        printf("link:%s=%.*s\n", path, (int)n, buf);
        return;
    }
    int fd = open(path, O_RDONLY);
    ssize_t n = read(fd, buf, sizeof buf);
    if (fd < 0 || n < 0) err(92, "%s", path);
    printf("file:%s=%.*s\n", path, (int)n, buf);
    close(fd);
}

static void pattern(int fd, unsigned char flip, size_t *at, size_t n) {
    unsigned char *buf = malloc(n);
    if (!buf) err(93, "malloc");
    for (size_t i = 0; i < n; ++i, ++*at)
        buf[i] = (unsigned char)(*at * 37 + (*at >> 8)) ^ flip;
    all(fd, buf, n);
    free(buf);
}

int main(int argc, char **argv) {
    // The image must run once per attempt. A health check must not rerun it.
    int runs = open("/data/runs", O_WRONLY | O_CREAT | O_APPEND, 0600);
    if (runs < 0) err(94, "/data/runs");
    all(runs, "x", 1);
    close(runs);
    const char *mode = argc > 1 ? argv[1] : "";
    if (!strcmp(mode, "report")) {
        char cwd[256];
        for (int i = 0; i < argc; ++i) printf("arg:%s\n", argv[i]);
        printf("cwd:%s\n", getcwd(cwd, sizeof cwd));
        for (char **e = environ; *e; ++e) printf("env:%s\n", *e);
        const char *paths[] = {"/etc/base", "/etc/conf", "/app", "/bin/link",
            "/doomed/file", "/doomed/kept", "/doomed/.wh.file", "/gone",
            "/opaque/old", "/opaque/new", "/opaque/.wh..wh..opq"};
        for (size_t i = 0; i < sizeof paths / sizeof *paths; ++i) show(paths[i]);
        fprintf(stderr, "report on stderr\n");
        return 23;
    }
    if (!strcmp(mode, "live")) {
        all(1, "out before\n", 11);
        all(2, "err before\n", 11);
        gate();
        all(1, "out after", 9);
        all(2, "err after", 9);
        return 0;
    }
    if (!strcmp(mode, "binary")) {
        // Odd writes, including one larger than a log segment.
        const size_t out[] = {1, 7, 113, 997, 4999}, error[] = {3, 250, 1300};
        size_t a = 0, b = 0;
        for (int i = 0; i < 5; ++i) {
            pattern(1, 0, &a, out[i]);
            if (i < 3) pattern(2, 255, &b, error[i]);
        }
        return 5;
    }
    if (!strcmp(mode, "burst")) {
        size_t total = strtoul(argv[2], NULL, 10);
        char *buf = malloc(total + 1);
        if (!buf) err(93, "malloc");
        for (size_t i = 0; i < total; i += 16)
            snprintf(buf + i, 17, "%015u\n", (unsigned)(i / 16));
        gate();
        for (size_t at = 0; at < total;) {
            size_t n = total - at < 3001 ? total - at : 3001;
            all(1, buf + at, n);
            at += n;
        }
        return 7;
    }
    if (!strcmp(mode, "hold")) {
        all(1, "holding\n", 8);
        gate();
        return 99;
    }
    errx(95, "unknown mode '%s'", mode);
}
"""


# --- OCI layout -----------------------------------------------------------

def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def directory(name):
    entry = tarfile.TarInfo(name)
    entry.type, entry.mode = tarfile.DIRTYPE, 0o755
    return entry, b""


def regular(name, data=b"", mode=0o644):
    entry = tarfile.TarInfo(name)
    entry.size, entry.mode = len(data), mode
    return entry, data


def symlink(name, target):
    entry = tarfile.TarInfo(name)
    entry.type, entry.linkname, entry.mode = tarfile.SYMTYPE, target, 0o777
    return entry, b""


def layer(*entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for entry, data in entries:
            tar.addfile(entry, io.BytesIO(data))
    return out.getvalue()


class Layout:
    """A directory layout. Layers are (uncompressed tar, use gzip) pairs."""

    def __init__(self, name, layers, diff_ids=None):
        self.path = IMAGES / name
        self.blobs = self.path / "blobs/sha256"
        self.blobs.mkdir(parents=True)
        arch = {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
        target = {"os": "linux", "architecture": arch}
        self.layers = [
            self.blob("layer.v1.tar+gzip", gzip.compress(tar, mtime=0)) if zipped
            else self.blob("layer.v1.tar", tar) for tar, zipped in layers]
        self.config = self.blob("config.v1+json", encode({
            **target,
            "config": {
                "Entrypoint": ["/bin/link"], "Cmd": ["report", "image default"],
                "Env": ["PATH=/bin", "GREETING=hello = image", "EMPTY="],
                "WorkingDir": "/srv/work"},
            "rootfs": {"type": "layers",
                       "diff_ids": diff_ids or [sha(tar) for tar, _ in layers]}}))
        self.manifest = self.blob("manifest.v1+json", encode({
            "schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": self.config, "layers": self.layers}))
        self.index({**self.manifest, "platform": target})
        (self.path / "oci-layout").write_bytes(encode({"imageLayoutVersion": "1.0.0"}))

    def blob(self, kind, data):
        digest = sha(data)
        (self.blobs / digest.split(":")[1]).write_bytes(data)
        return {"digest": digest, "size": len(data),
                "mediaType": "application/vnd.oci.image." + kind}

    def index(self, descriptor):
        (self.path / "index.json").write_bytes(encode({
            "schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [descriptor]}))

    def file(self, descriptor):
        return self.blobs / descriptor["digest"].split(":")[1]

    def check(self):
        """Independently verify every descriptor and diff ID on disk."""
        def read(descriptor):
            data = self.file(descriptor).read_bytes()
            assert len(data) == descriptor["size"] and sha(data) == descriptor["digest"]
            return data

        found, = json.loads((self.path / "index.json").read_bytes())["manifests"]
        manifest = json.loads(read(found))
        config = json.loads(read(manifest["config"]))
        plain = [gzip.decompress(read(d)) if d["mediaType"].endswith("+gzip") else read(d)
                 for d in manifest["layers"]]
        assert [sha(tar) for tar in plain] == config["rootfs"]["diff_ids"]


def build_app():
    (IMAGES / "app.c").write_text(APP)
    subprocess.run(["cc", "-O2", "-Wall", "-static", "-s",
                    "-o", IMAGES / "app", IMAGES / "app.c"], check=True, timeout=60)
    return (IMAGES / "app").read_bytes()


def app_layers(elf):
    return [
        (layer(directory("bin"), regular("bin/app", elf, 0o755),
               directory("etc"), regular("etc/base", b"from layer 1"),
               regular("etc/conf", b"from layer 1"),
               directory("doomed"), regular("doomed/file", b"bad"),
               regular("doomed/kept", b"kept"),
               directory("gone"), regular("gone/nested", b"bad"),
               directory("opaque"), regular("opaque/old", b"bad")), False),
        # An opaque marker hides lower layers only, even after a sibling.
        (layer(regular("etc/conf", b"from layer 2"), regular("doomed/.wh.file"),
               regular(".wh.gone"), directory("opaque"),
               regular("opaque/new", b"from layer 2"),
               regular("opaque/.wh..wh..opq")), True),
        (layer(regular("etc/conf", b"from layer 3"), symlink("bin/link", "app"),
               symlink("app", "/bin/app"), directory("srv"), directory("srv/work")), True),
    ]


# --- Harness --------------------------------------------------------------

def expired(*_):
    raise TimeoutError(f"no progress within {TEST_SECONDS}s")


class Pod:
    """One manager with one Pod, alpha, in a fresh state directory."""

    def __init__(self, name, layout, entrypoint=(), args=()):
        self.cwd = BASE / ("workload-" + name)
        self.dir = self.cwd / "pod-alpha"
        self.claim = self.dir / "claim"
        self.claim.mkdir(parents=True, mode=0o700)
        self.dir.chmod(0o700)
        os.mkfifo(self.claim / "gate", 0o600)
        (self.cwd / "pods.json").write_text(json.dumps(
            [dict(uid="alpha", pids=24, memoryMiB=96, cpuMillis=1000)]))
        (self.dir / "image.json").write_text(json.dumps(dict(
            layout=str(layout.path), entrypoint=list(entrypoint), args=list(args),
            segmentBytes=SEGMENT_BYTES, segments=SEGMENTS)))
        self.manager = None
        self.followers = []

    def start(self):
        self.unit = "bkd-" + uuid.uuid4().hex
        with open(self.cwd / "manager.stderr", "ab") as log:
            self.manager = subprocess.Popen(
                ["systemd-run", "--user", "--scope", "--quiet", "--unit=" + self.unit,
                 "-p", "Delegate=yes", "../worker", "manage"],
                cwd=self.cwd, env=dict(os.environ, HOST_SENTINEL="leaked"),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        return self

    def event(self, *codes, attempt=1, op="assign", uid="alpha"):
        self.manager.stdin.write(encode(dict(
            op=op, uid=uid, node="n1", attempt=attempt, revision=attempt)) + b"\n")
        self.manager.stdin.flush()
        line = self.manager.stdout.readline()
        assert line, f"manager closed stdout, exit={self.manager.poll()}"
        reply = json.loads(line)
        assert reply["code"] in codes, reply
        return reply

    def shutdown(self):
        """EOF on stdin must stop every Pod and exit cleanly."""
        self.manager.stdin.close()
        status = self.manager.wait()
        assert status == 0, f"manager exit={status}"
        self.manager.stdout.close()
        self.manager = None

    def cleanup(self):
        """Leave no process behind after a failure."""
        if self.manager:
            subprocess.run(["systemctl", "--user", "kill", "--signal=KILL",
                            self.unit + ".scope"], timeout=10, capture_output=True)
            self.manager.kill()
            self.manager.wait(timeout=10)
        for follower in self.followers:
            if follower.poll() is None:
                follower.kill()
                follower.wait(timeout=10)

    def journal(self):
        return json.loads((self.dir / "journal").read_text())

    def terminal(self):
        """Block on directory events until the journal records an exit status."""
        libc = ctypes.CDLL(None, use_errno=True)
        fd = libc.inotify_init1(os.O_CLOEXEC)
        assert fd >= 0, os.strerror(ctypes.get_errno())
        try:
            # IN_CLOSE_WRITE | IN_MOVED_TO, armed before the first read.
            assert libc.inotify_add_watch(fd, os.fsencode(self.dir), 0x8 | 0x80) >= 0
            while True:
                state = self.journal()
                if state["status"] != -1:
                    assert state["status"] >= 0, state
                    return state
                os.read(fd, 65536)
        finally:
            os.close(fd)

    def logs(self, attempt=1):
        done = subprocess.run(["../../worker", "logs", f"alpha/{attempt}"],
                              cwd=self.dir, capture_output=True)
        assert done.returncode == 0, done
        return done.stdout, done.stderr

    def follow(self, attempt=1):
        follower = subprocess.Popen(["../../worker", "follow", f"alpha/{attempt}"],
                                    cwd=self.dir, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        self.followers.append(follower)
        return follower

    def followed(self, attempt=1):
        follower = self.follow(attempt)
        out, error = follower.communicate()
        assert follower.returncode == 0, (follower.returncode, error)
        return out, error

    def open_gate(self):
        """Return once the workload itself has opened the FIFO."""
        return os.open(self.claim / "gate", os.O_WRONLY | os.O_CLOEXEC)

    def runs(self):
        path = self.claim / "runs"
        return path.stat().st_size if path.exists() else 0

    def disk(self):
        total = 0
        for root, _, files in os.walk(self.dir):
            for name in files:
                try:
                    total += os.lstat(os.path.join(root, name)).st_size
                except FileNotFoundError:
                    pass  # Atomic replacement or rootfs collection.
        return total


def same(actual, expected, what):
    if actual != expected:
        raise AssertionError(f"{what}: got {len(actual)} bytes {actual[:300]!r}, "
                             f"expected {len(expected)} bytes {expected[:300]!r}")


TESTS = []


def case(name, *args):
    def add(function):
        TESTS.append((name, function, args))
        return function
    return add


def release(gate):
    os.write(gate, b"g")
    os.close(gate)


# --- Workloads ------------------------------------------------------------

@case("inherit", [], [], ["/bin/link", "report", "image default"])
@case("args", [], ["report", "two words", "", "q\"'\\$HOME", "\u00fc"],
      ["/bin/link", "report", "two words", "", "q\"'\\$HOME", "\u00fc"])
@case("command", ["/app", "report"], ["override"], ["/app", "report", "override"])
def configuration(pod_name, image, entrypoint, args, argv):
    pod = Pod(pod_name, image, entrypoint, args)
    yield pod
    began = time.monotonic()
    pod.start()
    assert pod.event("ok")["value"] == "alpha/1"
    print(f"  cold start to ok: {(time.monotonic() - began) * 1000:.0f} ms")
    assert pod.terminal()["status"] == 23
    out, error = pod.logs()
    same(error, b"report on stderr\n", "stderr")
    lines = out.decode().splitlines()

    def field(kind):
        return [line[len(kind) + 1:] for line in lines if line.startswith(kind + ":")]

    assert field("arg") == argv, field("arg")
    assert field("cwd") == ["/srv/work"], field("cwd")
    env = field("env")
    for expected in ("PATH=/bin", "GREETING=hello = image", "EMPTY="):
        assert env.count(expected) == 1, env
    assert not [e for e in env if e.startswith(("HOST_SENTINEL=", "BKD_"))], env
    assert field("link") == ["/app=/bin/app", "/bin/link=app"], field("link")
    assert field("file") == [
        "/etc/base=from layer 1", "/etc/conf=from layer 3",
        "/doomed/file=absent", "/doomed/kept=kept", "/doomed/.wh.file=absent",
        "/gone=absent", "/opaque/old=absent", "/opaque/new=from layer 2",
        "/opaque/.wh..wh..opq=absent"], field("file")
    assert pod.followed() == (out, error)
    pod.event("duplicate")
    pod.shutdown()
    # Output and status survive the manager. Replay does not run it again.
    assert pod.logs() == (out, error)
    pod.start()
    pod.event("duplicate")
    assert pod.journal()["status"] == 23 and pod.runs() == 1
    pod.shutdown()


@case("live")
def live(name, image):
    pod = Pod(name, image, args=["live"])
    yield pod
    pod.start().event("ok")
    follower = pod.follow()
    same(follower.stdout.readline(), b"out before\n", "live stdout")
    same(follower.stderr.readline(), b"err before\n", "live stderr")
    assert pod.logs() == (b"out before\n", b"err before\n")
    gate = pod.open_gate()
    # The workload cannot exit until this byte arrives.
    assert pod.journal()["status"] == -1 and follower.poll() is None
    release(gate)
    out, error = follower.communicate()
    same(out, b"out after", "followed stdout")
    same(error, b"err after", "followed stderr")
    assert follower.returncode == 0
    assert pod.terminal()["status"] == 0 and pod.runs() == 1
    assert pod.logs() == (b"out before\nout after", b"err before\nerr after")
    pod.shutdown()


@case("binary")
def binary(name, image):
    def pattern(size, flip):
        return bytes(((i * 37 + (i >> 8)) & 255) ^ flip for i in range(size))

    pod = Pod(name, image, args=["binary"])
    yield pod
    pod.start().event("ok")
    assert pod.terminal()["status"] == 5
    for out, error in (pod.logs(), pod.followed()):
        same(out, pattern(1 + 7 + 113 + 997 + 4999, 0), "binary stdout")
        same(error, pattern(3 + 250 + 1300, 255), "binary stderr")
    pod.shutdown()


@case("rotation")
def rotation(name, image):
    pod = Pod(name, image, args=["burst", str(BURST_BYTES)])
    yield pod
    pod.start().event("ok")
    gate = pod.open_gate()
    before = pod.disk()
    release(gate)
    assert pod.terminal()["status"] == 7
    out, error = pod.logs()
    full = b"".join(b"%015d\n" % i for i in range(BURST_BYTES // 16))
    assert full.endswith(out), (len(out), out[:80], out[-80:])
    assert SEGMENT_BYTES <= len(out) <= CAPACITY, len(out)
    same(error, b"", "burst stderr")
    assert pod.followed() == (out, error)
    growth = pod.disk() - before
    assert growth <= CAPACITY + 65536, f"state grew {growth} bytes"
    print(f"  wrote {BURST_BYTES}, retained newest {len(out)} of at most {CAPACITY}")
    pod.shutdown()


@case("stop")
def stop(name, image):
    pod = Pod(name, image, args=["hold"])
    yield pod
    pod.start()
    for attempt in (1, 2):
        pod.event("ok", attempt=attempt)
        follower = pod.follow(attempt)
        same(follower.stdout.readline(), b"holding\n", "held stdout")
        state = pod.journal()
        assert state["status"] == -1 and state["active"]["attempt"] == attempt, state
        pidfd = os.pidfd_open(state["pid"])
        try:
            if attempt == 1:
                pod.event("ok", attempt=attempt, op="exit")
            else:
                pod.shutdown()  # EOF has to stop a running workload too.
            select.select([pidfd], [], [])
        finally:
            os.close(pidfd)
        assert follower.communicate() == (b"", b"") and follower.returncode == 0
        status = pod.terminal()["status"]
        assert status != 99, "workload passed the closed gate"
        assert pod.logs(attempt) == (b"holding\n", b"") and pod.runs() == attempt
        print(f"  attempt {attempt} stopped, status={status}")


# --- Invalid images -------------------------------------------------------

def flip(path):
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 1
    path.write_bytes(data)


def rejected(name, image, outside=None, allow_scoped=False):
    """Expect imageError, nothing executed and nothing touched outside root."""
    pod = Pod(name, image)
    victims = [pod.cwd / "victim", pod.dir / "victim"]
    if outside:
        outside.mkdir()
        victims.append(outside / "victim")
    for victim in victims:
        victim.write_text("untouched")
    yield pod
    pod.start()
    # Resolving a symlink inside the rootfs is also safe, so it may succeed.
    code = pod.event("imageError", *(["ok"] if allow_scoped else []))["code"]
    if code == "imageError":
        assert pod.runs() == 0, "rejected image was executed"
    for victim in victims:
        assert victim.read_text() == "untouched", victim
    escaped = [p for p in (pod.cwd / "escaped", pod.dir / "escaped") if p.exists()]
    assert not escaped, escaped
    if outside:
        assert [p.name for p in outside.iterdir()] == ["victim"]
    # One bad image must not take the manager down.
    pod.event("unknownPod", uid="missing")
    pod.shutdown()


def invalid_cases(layers):
    """Yield (name, layout, rejected() options) for each invalid image."""
    def image(name, extra=(), **kwargs):
        return Layout("bad-" + name, layers + list(extra), **kwargs)

    for name in ("layer", "config", "manifest"):
        bad = image(name)
        flip(bad.file(bad.layers[1] if name == "layer" else getattr(bad, name)))
        yield "tampered-" + name, bad, {}

    bad = image("truncated")
    path = bad.file(bad.layers[1])
    path.write_bytes(path.read_bytes()[:-1])
    yield "truncated-layer", bad, {}

    bad = image("missing")
    bad.file(bad.layers[2]).unlink()
    yield "missing-layer", bad, {}

    wrong = [sha(tar) for tar, _ in layers]
    wrong[1] = sha(b"not this layer")
    yield "wrong-diff-id", image("diff", diff_ids=wrong), {}

    # The file exists and is a valid manifest, but the digest is a path.
    bad = image("digest")
    (bad.path / "manifest").write_bytes(bad.file(bad.manifest).read_bytes())
    bad.index({**bad.manifest, "digest": "sha256:../../manifest"})
    yield "digest-traversal", bad, {}

    for name, entry in {
        "parent": regular("../escaped", b"bad"),
        "nested": regular("etc/../../escaped", b"bad"),
        "whiteout": regular("../.wh.victim"),
    }.items():
        yield "traversal-" + name, image(name, [(layer(entry), True)]), {}

    for name, leaf in {"write": "escaped", "whiteout": ".wh.victim"}.items():
        outside = BASE / f"workload-outside-{name}"
        yield "symlink-" + name, image("link-" + name, [
            (layer(symlink("out", str(outside)), regular("out/" + leaf)), True),
        ]), dict(outside=outside, allow_scoped=True)


# --- Runner ---------------------------------------------------------------

def run(name, test):
    """Each test yields its Pod before starting it, for cleanup and diagnosis."""
    print(f"workload {name}", flush=True)
    signal.alarm(TEST_SECONDS)
    pod = None
    try:
        pod = next(test)
        for _ in test:
            raise AssertionError("unexpected yield")
    except BaseException:
        signal.alarm(0)
        if pod:
            log = pod.cwd / "manager.stderr"
            if log.exists():
                sys.stderr.write(f"--- {name} manager stderr\n"
                                 + log.read_text(errors="replace")[-8000:] + "---\n")
        raise
    finally:
        signal.alarm(0)
        if pod:
            pod.cleanup()


def main():
    assert WORKER.is_file(), "run next to the built ./worker"
    signal.signal(signal.SIGALRM, expired)
    IMAGES.mkdir()
    layers = app_layers(build_app())
    image = Layout("good", layers)
    image.check()
    selected = set(sys.argv[1:])
    count = 0
    for name, function, args in TESTS:
        if not selected or name in selected:
            run(name, function(name, image, *args))
            count += 1
    for name, bad, options in invalid_cases(layers):
        if not selected or name in selected:
            run(name, rejected(name, bad, **options))
            count += 1
    assert count, f"no test matches {sorted(selected)}"
    print(f"{count} OCI workload, log, lifecycle and rejection tests passed")


if __name__ == "__main__":
    main()
