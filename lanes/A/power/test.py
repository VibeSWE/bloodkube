"""Local synthetic power cuts against real guest ext4 and the lane A binary."""
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import threading

from cache import Disk

work = Path(sys.argv[1])
kernel = Path(sys.argv[2]).resolve(strict=True)
os.chdir(work)


def build():
    subprocess.run(["blood", "build", "--offline", "-o", "provider"], check=True)
    # Add blocking serial markers only to a second copy in the staging area.
    io = Path("io.c")
    source = io.read_text()
    source = source.replace("int bk_a_write(", '''
#include <stdlib.h>
static int pending;
static void cut(const char *name) {
    if (!strcmp(name, getenv("POWER_CUT"))) {
        dprintf(1, "CUT %s\\n", name);
        for (;;) pause();
    }
}
int bk_a_write(''')
    source = source.replace("    return write(fd, p, n) == (ssize_t)n ? 0 : -1;", '''
    if (!strcmp(getenv("POWER_CUT"), "partial")) {
        if (write(fd, p, n/2) != (ssize_t)(n/2) || fsync(fd)) return -1;
        cut("partial");
    }
    if (write(fd, p, n) != (ssize_t)n) return -1;
    pending = 1;
    cut("written");
    if (!strcmp(getenv("POWER_CUT"), "cached")) {
        if (sync_file_range(fd, 0, 0, SYNC_FILE_RANGE_WRITE |
                            SYNC_FILE_RANGE_WAIT_AFTER)) return -1;
        cut("cached");
    }
    return 0;''')
    source = source.replace("return fsync(fd);", '''
    int rc = fsync(fd);
    if (pending && !rc) cut("synced");
    return rc;''')
    for point, statement in [
        ("copied", "if (write(next, data, n) != (ssize_t)n) goto done;"),
        ("stable", "if (fsync(next)) goto done;"),
        ("renamed", 'if (renameat(dir, tmp, dir, "store.wal")) goto done;'),
        ("durable", "if (fsync(dir)) goto done;"),
    ]:
        assert source.count(statement) == 1
        source = source.replace(statement, statement + f'\n    cut("{point}");')
    io.write_text(source)
    subprocess.run(["blood", "build", "--offline", "-o", "instrumented"], check=True)
    for name in ["dev", "proc", "data", "lib64", "usr/lib"]:
        Path(name).mkdir(parents=True)
    files = ["dev", "proc", "data", "init", "provider", "instrumented", "lib64", "usr", "usr/lib"]
    for line in subprocess.check_output(["ldd", "./provider"], text=True).splitlines():
        for token in line.split():
            if token.startswith("/"):
                target = Path(token[1:])
                target.parent.mkdir(exist_ok=True, parents=True)
                shutil.copy(token, target)
                files.append(str(target))
    return files


def boot(image, batch, point, expected_image=None):
    path = work / "disk.sock"
    path.unlink(missing_ok=True)
    disk = Disk(image, path)
    cmd = ["qemu-system-x86_64", "-accel", "kvm", "-cpu", "host", "-m", "512", "-nodefaults",
           "-display", "none", "-no-reboot", "-nic", "none", "-serial", "stdio",
           "-kernel", kernel, "-initrd", "ramfs",
           "-append", f"console=ttyS0 quiet panic=-1 -- /{batch} {point}",
           "-drive", f"file=nbd:unix:{path},format=raw,if=virtio,cache=writeback"]
    replies = []
    log = []
    marker = "DONE" if point == "recover" else f"CUT {point}"
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                          stderr=subprocess.STDOUT, text=True, errors="replace") as vm:
        timer = threading.Timer(30, vm.kill)
        timer.start()
        try:
            for line in vm.stdout:
                line = line.strip()
                log.append(line)
                if line == marker:
                    vm.kill()  # No shutdown, unmount or final cache flush.
                    break
                if line.startswith("{"):
                    replies.append(json.loads(line))
            else:
                raise RuntimeError(f"{point}: {log[:12]} {disk.error}")
        finally:
            timer.cancel()
            vm.kill()
            status = vm.wait()
    assert status == -9
    if expected_image:
        assert f"IMAGE {expected_image}" in log, (point, expected_image, log[:3])
    disk.finish()
    assert disk.flushes > 0, (point, log[-5:])
    # ext4 s_feature_incompat bit RECOVER must be set on the stable image.
    assert disk.stable[1024 + 96] & 4, "expected an unclean ext4 journal"
    return disk.stable, replies, disk.flushes, len(disk.dirty)


def q(op, rev=0, key="", value="", request=""):
    return dict(op=op, revision=rev, key=key, value=value, request=request)


def fixture(rotation):
    # Synthetic cold prefix for rotation only. Use large request IDs to
    # reach the real threshold without bloating watch and serial output.
    seed = Path("seed")
    seed.mkdir(exist_ok=True)
    base = 257 if rotation else 0
    if rotation:
        for start in range(0, base, 15):
            batch = [q("put", i, "cold", str(i), str(i).zfill(65000))
                     for i in range(start, min(start+15, base))]
            subprocess.run(["./provider", seed], input=json.dumps(batch), text=True,
                           check=True, stdout=subprocess.DEVNULL)
        assert (seed / "store.wal").stat().st_size + 65000 > 16777216
    subprocess.run(["mkfs.ext4", "-q", "-F", "-E", "lazy_itable_init=0,lazy_journal_init=0",
                    "-d", seed, "disk.img", "64M"], check=True)
    prefix = [q("put", 0, "old", "yes", "create"),
              q("delete", base+1, "old", "", "delete"),
              q("compact", base+1, request="compact")]
    change = q("put", 0, "new", "durable", "X" * (65000 if rotation else 1))
    probes = [q("list"), q("watch", base), q("watch", base+1), *prefix, change, q("list")]
    for name, batch in [("prefix", prefix), ("write", [change]), ("probe", probes)]:
        Path(name).write_text(json.dumps(batch))
    with open("ramfs", "wb") as dest:
        subprocess.run(["cpio", "--quiet", "-o", "-H", "newc"], text=True,
                       input="\n".join(files + ["prefix", "write", "probe"]) + "\n",
                       stdout=dest, check=True)
    return Path("disk.img").read_bytes(), base


def exercise(rotation):
    image, base = fixture(rotation)
    points = ["cached", "partial", "written", "synced", "ack"]
    if rotation:
        points += ["copied", "stable", "renamed", "durable"]
    for point in points:
        stable, out, flushes, dirty = boot(image, "write", point)
        if point == "cached":
            assert dirty > 0, "expected volatile block writes before fsync"
        if point == "ack":
            assert out[-1]["outcome"]["value"] == str(base+3)
        assert len(out) == 3 + (point == "ack") and all(
            r["outcome"]["code"] == "ok" for r in out), (point, out)
        assert [r["cursor"] for r in out[:3]] == [base+1, base+2, base+2]
        # A rename before the directory barrier can expose either full image.
        expected = "legacy"
        if rotation and point not in ("copied", "stable"):
            expected = None if point == "renamed" else "v2"
        _, replies, _, _ = boot(stable, "probe", "recover", expected)
        snap, expired, replay, create, delete, compact, retry, final = replies
        committed = snap["cursor"] == base+3
        if point != "written":
            assert committed == (point in ("synced", "ack")), (point, snap)
        assert snap["cursor"] == base + 2 + committed
        assert expired["outcome"]["retry"] == "relist"
        assert [e["deleted"] for e in replay["events"]] == ([True, False] if committed else [True])
        assert all(r["outcome"]["code"] == "duplicate" for r in [create, delete, compact])
        assert retry["outcome"]["code"] == ("duplicate" if committed else "ok")
        rows = {"new": "durable"}
        if rotation:
            rows["cold"] = "256"
        assert final["cursor"] == base+3
        assert {e["key"]: e["value"] for e in final["events"]} == rows
        if committed:
            assert snap == final
        else:
            assert [e["key"] for e in snap["events"]] == (["cold"] if rotation else [])
        assert [e["revision"] for e in replay["events"]] == list(range(base+2, snap["cursor"]+1))
        print("rotation" if rotation else "append", point, "flushes", flushes,
              "volatile writes", dirty, "retry", retry["outcome"]["code"], flush=True)


print("kernel", kernel, "host", platform.release(), flush=True)
files = build()
exercise(False)
exercise(True)
print("14 VM cuts + 14 recovery boots passed")
