"""Disposable KVM guest only. No login session is ever created."""
import ctypes
import os
from pathlib import Path
import subprocess as sp
import sys
import time

home = Path("/home/bk")
state = home / ".local/state/bloodkube"
cmdline = Path("/proc/cmdline").read_text()
phase = cmdline.split("bk.phase=")[1].split()[0]
ready = home / "ready"


def user(*cmd, cwd=home):
    return sp.check_output(cmd, cwd=cwd, user=1000, group=1000, extra_groups=[],
                           env=dict(PATH="/usr/bin", HOME=str(home), USER="bk",
                                    XDG_RUNTIME_DIR="/run/user/1000"), text=True)


def ops(*args):
    return user("python3", "-IB", "/bkops.py", *args)


def disk(name):
    # Probe order differs between PCI and MMIO. Select disks by serial.
    for _ in range(100):
        for serial in Path("/sys/block").glob("vd*/serial"):
            if serial.read_text().strip() == name:
                return "/dev/" + serial.parent.name
        time.sleep(0.02)
    raise SystemExit("missing disk " + name)


def prepare():
    # Some ARM kernels have no built-in RTC. Certificates need real time.
    time.clock_settime(time.CLOCK_REALTIME, int(cmdline.split("bk.time=")[1].split()[0]))
    for name in ("dev", "proc", "sys", "run", "home", "backup"):
        fs = {"dev": "devtmpfs", "sys": "sysfs", "run": "tmpfs"}.get(name, name)
        if name in ("home", "backup"):
            sp.run(["mount", "-t", "ext4", disk(name), "/" + name], check=True)
        elif name != "proc":
            sp.run(["mount", "-t", fs, fs, "/" + name], check=True)
        if name == "sys":
            for module in sorted(Path("/").glob("module-*.ko"), key=lambda p: int(p.stem[7:])):
                sp.run(["insmod", module], check=True)
    sp.run(["mount", "-t", "cgroup2", "none", "/sys/fs/cgroup"], check=True)
    if phase != "restart":
        home.mkdir(mode=0o700)
        os.chown(home, 1000, 1000)
        os.chown("/backup", 1000, 1000)
        if phase == "restore":
            assert not state.exists() and not (home / ".config").exists()
            user("mkdir", "-p", state.parent)
            ops("restore", "/bloodkube", "/backup/node.tar", state)
            assert (state / "identity").read_bytes() == Path("/backup/identity").read_bytes()
            assert (state / "api/store.wal").read_bytes() == Path("/backup/wal").read_bytes()
        ops("install", "/bloodkube", "red", "n1", "combined", "--mount", "/home")
        user("python3", "-IB", "/enroll.py", "init-ca", home / "issuer", "red")
        user("python3", "-IB", "/enroll.py", "enroll", home / "issuer", state)
        user("mkdir", "-m", "700", home / "admin")
        user("python3", "-IB", "/enroll.py", "enroll", home / "issuer", home / "admin", "--admin")
        units = home / ".config/systemd/user"
        user("systemctl", "--user", "--no-reload", "enable", "bloodkube.service")
        drop = units / "bloodkube.service.d"
        user("mkdir", drop)
        user("sh", "-c", "echo '[Service]\nStandardOutput=append:/home/bk/ready' > " + str(drop / "test.conf"))
    user("touch", ready)
    ready.write_bytes(b"")
    assert "ok      lingering" in ops("boot-check")
    os.execv("/usr/lib/systemd/systemd", ["systemd"])


def verify():
    # Consume readiness events without starting the user manager or its unit.
    libc = ctypes.CDLL(None)
    fd = libc.inotify_init1(os.O_CLOEXEC)
    assert fd >= 0 and libc.inotify_add_watch(fd, bytes(ready), 2) >= 0
    while "ready worker " not in ready.read_text():
        os.read(fd, 4096)
    assert "ready server " in ready.read_text()
    assert sp.check_output(["loginctl", "show-user", "bk", "-p", "Linger"], text=True).strip() == "Linger=yes"
    # pam_systemd may register the lingering manager as a session.
    sessions = sp.check_output(["loginctl", "list-sessions", "--no-legend"], text=True)
    for row in sessions.splitlines():
        kind = sp.check_output(["loginctl", "show-session", row.split()[0], "-p", "Class"], text=True)
        assert kind.strip() == "Class=manager", (row, kind)
    assert user("systemctl", "--user", "is-active", "bloodkube.service").strip() == "active"
    user("/bloodkube", "doctor", cwd=state)
    port = next(line.split()[3] for line in ready.read_text().splitlines() if line.startswith("ready server "))
    pid = user("systemctl", "--user", "show", "-p", "MainPID", "--value", "bloodkube.service").strip()
    user("nsenter", "-t", pid, "-U", "-n", "--preserve-credentials", "--",
         "python3", "-IB", "/guest.py", "client", port)
    user("systemctl", "--user", "stop", "bloodkube.service")
    if phase == "restart":
        ops("backup", state, "/backup/node.tar")
        for src, dst in [("identity", "identity"), ("api/store.wal", "wal")]:
            Path("/backup", dst).write_bytes((state / src).read_bytes())
    os.sync()
    print("GUEST", os.uname().machine, os.uname().release, flush=True)
    print("PASS linger", phase, Path("/proc/sys/kernel/random/boot_id").read_text().strip(), flush=True)
    sp.run(["systemctl", "--force", "--force", "poweroff"], check=True)


if not Path("/bk-fixture").is_file():
    raise SystemExit("guest only")
if sys.argv[1] == "client":
    # A bound object for a different node exercises the API without a sandbox.
    import runpy
    api = runpy.run_path("/fixtures.py")
    port = int(sys.argv[2])
    if phase == "install":
        api["seed"](home / "admin", port, "n2")
    pod = api["request"](home / "admin", port, "GET", api["PODS"] + "/p")
    assert pod["metadata"]["uid"] == "u1" and pod["spec"]["nodeName"] == "n2"
    sys.exit(0)
if os.geteuid():
    raise SystemExit("guest only")
if sys.argv[1] == "prepare" and os.getpid() == 1:
    prepare()
elif sys.argv[1] == "verify":
    verify()
