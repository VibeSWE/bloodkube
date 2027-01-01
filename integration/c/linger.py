"""Boot an offline, disposable systemd machine. Requires the Arch Linux host layout."""
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
F = HERE.parents[1] / "lanes/F"
sys.path.append(str(HERE.parents[1] / "lanes/A/power"))
from kvm import Host


def build(root, binary, host):
    def write(name, data):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        return path

    def copy(src, name=None):
        dst = root / (name or str(src).lstrip("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        dst.chmod(0o755 if os.access(src, os.X_OK) else 0o644)

    for d in "dev proc sys run home backup tmp var/tmp var/log etc/systemd usr/bin usr/lib".split():
        (root / d).mkdir(parents=True, exist_ok=True)
    for link, target in [("bin", "usr/bin"), ("sbin", "usr/bin"), ("lib", "usr/lib"),
                         ("lib64", "usr/lib"), ("usr/bin/sh", "bash"), ("var/run", "../run")]:
        (root / link).symlink_to(target)
    write("init", "#!/bin/bash\nmount -t proc proc /proc && exec python3 -IB /guest.py prepare\n").chmod(0o755)
    write("bk-fixture", "")
    write("etc/os-release", 'ID=arch\nNAME=Fixture\n')
    write("etc/passwd", "root:x:0:0:root:/root:/bin/sh\nbk:x:1000:1000:bk:/home/bk:/bin/sh\n")
    write("etc/group", "root:x:0:\nbk:x:1000:\ntty:x:5:\n")
    write("etc/pam.d/systemd-user", "account required pam_permit.so\nsession required pam_systemd.so\n")
    write("var/lib/systemd/linger/bk", "")
    write("etc/ssl/openssl.cnf", "")
    write("etc/machine-id", "")
    copy(HERE / "linger_guest.py", "guest.py")
    copy(F / "fixtures.py", "fixtures.py")
    copy(F / "ops/bkops.py", "bkops.py")
    copy(F / "enrollment/enroll.py", "enroll.py")
    copy(binary, "bloodkube")
    lib = Path("/usr/lib")
    std = lib / f"python{sys.version_info.major}.{sys.version_info.minor}"
    shutil.copytree(std, root / std.relative_to("/"),
                    ignore=shutil.ignore_patterns("site-packages", "__pycache__", "test", "tests"))
    programs = [Path("/usr/bin") / n for n in
                "bash mount nsenter mkdir touch python3 openssl dbus-daemon loginctl systemctl".split()]
    programs += [lib / "systemd" / n for n in
                 "systemd systemd-executor systemd-logind systemd-user-runtime-dir systemd-shutdown".split()]
    programs += [lib / "security/pam_permit.so", lib / "security/pam_systemd.so"]
    for src in programs:
        copy(src)
    if host.modules(root):
        programs.append(Path("/usr/bin/insmod"))
        copy(programs[-1])
    # Only packaged libraries and tools. No host accounts, keys or environment.
    libs = sp.check_output(["ldd", binary, *programs, *std.glob("lib-dynload/*.so")], text=True)
    for path in set(re.findall(r"\s(/\S+) \(0x", libs)):
        copy(path, path.lstrip("/").replace("usr/lib64/", "usr/lib/"))
    units = lib / "systemd"
    for kind in ("system", "user"):
        for pattern in ["*.target", "*.slice"]:
            for src in (units / kind).glob(pattern):
                if not src.is_symlink():
                    copy(src)
    for unit in ["user@.service", "user-runtime-dir@.service", "systemd-logind.service", "dbus.socket"]:
        copy(units / "system" / unit)
    write("etc/dbus.conf", """<busconfig><type>system</type>
<listen>systemd:</listen><policy context="default"><allow user="*"/>
<allow own="*"/><allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>""")
    write("etc/systemd/system/dbus.service", """[Unit]
Requires=dbus.socket
[Service]
ExecStart=/usr/bin/dbus-daemon --nofork --nopidfile --config-file=/etc/dbus.conf
""")
    write("etc/systemd/system/default.target", """[Unit]
Requires=verify.service
FailureAction=poweroff-force
""")
    write("etc/systemd/system/verify.service", f"""[Unit]
Requires=systemd-logind.service dbus.service
FailureAction=poweroff-force
After=systemd-logind.service dbus.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IB /guest.py verify
StandardOutput=tty
StandardError=tty
TTYPath=/dev/{host.console}
""")
    with (root.parent / "initrd").open("wb") as out:
        sp.run(["cpio", "--quiet", "-o", "-H", "newc", "-R", "0:0"], cwd=root, check=True,
               input="".join(str(p.relative_to(root))+"\n" for p in root.rglob("*")), text=True, stdout=out)


def main(binary, work, host):
    host.native(binary)
    build(work / "root", binary, host)
    for disk in ["origin", "clean", "backup"]:
        sp.run(["mkfs.ext4", "-qF", disk, "128M"], cwd=work, check=True)
    boots = set()
    for phase in ["install", "restart", "restore"]:
        disk = "clean" if phase == "restore" else "origin"
        args = host.qemu(1024, "initrd", "systemd.log_target=console systemd.log_level=warning "
                         f"systemd.crash_action=poweroff bk.phase={phase} bk.time={int(time.time())}",
                         [("home", f"file={disk}"), ("backup", "file=backup")])
        try:
            log = sp.check_output(args, cwd=work, stdin=sp.DEVNULL, stderr=sp.STDOUT, timeout=90)
        except (sp.TimeoutExpired, sp.CalledProcessError) as e:
            print((e.output or b"").decode(errors="replace")[-6500:])
            raise SystemExit(f"{phase} failed")
        lines = log.decode(errors="replace")
        match = re.search(f"PASS linger {phase} ([a-f0-9-]{{36}})", lines)
        if not match or match[1] in boots:
            raise SystemExit(lines[-6500:])
        host.booted(lines.splitlines())
        print(match[0], flush=True)
        boots.add(match[1])


if __name__ == "__main__":
    if os.geteuid() == 0 or not __debug__:
        raise SystemExit("ordinary user and Python assertions required")
    host = Host()
    print(f"{host.arch} kernel {host.kernel} guest {host.release}", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(sys.argv[1]).resolve(strict=True), Path(tmp), host)
