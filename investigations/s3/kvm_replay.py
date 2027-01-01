"""Unprivileged Linux x86_64 KVM runner for the staged S4 guest payload."""
import gzip
import hashlib
import json
import lzma
import os
from pathlib import Path
import platform
import re
import select
import shutil
import signal
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from vm_replay import run_suite

HERE = Path(__file__).resolve().parent


def modules():
    # Use only the dependencies of the guest disk and filesystem drivers.
    seen = set()
    modprobe = shutil.which("modprobe") or "/sbin/modprobe"
    for driver in ("virtio_pci", "virtio_blk", "ext4"):
        lines = subprocess.check_output([modprobe, "--show-depends", "--ignore-install", driver],
                                        text=True).splitlines()
        for line in lines:
            if not line.startswith("insmod "):
                continue
            path = Path(line.split()[1])
            if path in seen:
                continue
            seen.add(path)
            if path.suffix == ".zst":
                yield subprocess.check_output(["zstd", "-dc", path])
            elif path.suffix == ".xz":
                yield lzma.decompress(path.read_bytes())
            elif path.suffix == ".gz":
                yield gzip.decompress(path.read_bytes())
            elif path.suffix == ".ko":
                yield path.read_bytes()
            else:
                raise ValueError(path)


def initramfs(work, drivers):
    # Linux newc archive. No host root volume or host init scripts in the VM.
    out = bytearray()

    def entry(name, mode, data=b"", major=0, minor=0):
        fields = [len(out)+1, mode, 0, 0, 1, 0, len(data), 0, 0, major, minor, len(name)+1, 0]
        out.extend(("070701" + "".join(f"{v:08x}" for v in fields) + name + "\0").encode())
        out.extend(bytes(-len(out) % 4))
        out.extend(data)
        out.extend(bytes(-len(out) % 4))

    for name in ("dev", "data", "proc", "tmp", "lib", "lib64"):
        entry(name, 0o040755)
    entry("dev/console", 0o020600, major=5, minor=1)
    for name in ("init", "worker", "lib/libc.so.6", "lib64/ld-linux-x86-64.so.2"):
        entry(name, 0o100755, (HERE / Path(name).name).read_bytes())
    for i, data in enumerate(drivers):
        entry(f"module-{i}.ko", 0o100600, data)
    entry("TRAILER!!!", 0)
    (work / "initramfs").write_bytes(out)


def verify_kvm(channel):
    channel.settimeout(10)
    with channel.makefile("rb") as incoming:
        assert "QMP" in json.loads(incoming.readline())
        for name in ("qmp_capabilities", "query-kvm"):
            channel.sendall(json.dumps({"execute": name}).encode() + b"\n")
            for line in incoming:
                response = json.loads(line)
                if "event" not in response:
                    break
            else:
                raise RuntimeError("QEMU monitor disconnected")
            if "error" in response:
                raise RuntimeError(response)
        if not (response["return"]["enabled"] and response["return"]["present"]):
            raise RuntimeError("KVM unavailable")


def boot(work, disk, mode):
    monitor, child = socket.socketpair()
    with monitor, child:
        cmd = ["qemu-system-x86_64", "-no-user-config", "-nodefaults", "-no-reboot",
               "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "512", "-smp", "2",
               "-device", "virtio-rng-pci", "-display", "none", "-nic", "none", "-serial", "stdio",
               "-chardev", f"socket,id=ctl,fd={child.fileno()}", "-object", "monitor-qmp,id=monitor,chardev=ctl",
               "-kernel", work / "kernel", "-initrd", work / "initramfs",
               "-append", f"console=ttyS0,115200 loglevel=6 panic=0 rdinit=/init -- {mode}",
               "-drive", f"file={disk},if=virtio,format=raw,cache=none"]
        barrier = rb"S4-DONE" if mode in ("pending", "answered") else rb"S4-CUT [aAbBt]+!"
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              pass_fds=(child.fileno(),), bufsize=0) as vm:
            child.close()
            try:
                verify_kvm(monitor)
                output = bytearray()
                deadline = monotonic() + 60
                while not re.search(barrier, output):
                    if not select.select([vm.stdout], [], [], max(0, deadline-monotonic()))[0]:
                        raise TimeoutError(output.decode(errors="replace"))
                    chunk = os.read(vm.stdout.fileno(), 4096)
                    output.extend(chunk)
                    if not chunk or b"S4-FAILED" in output or b"Kernel panic" in output:
                        raise RuntimeError(output.decode(errors="replace"))
                vm.kill()
                assert vm.wait(timeout=10) == -signal.SIGKILL
                return output.decode(errors="replace").replace("\r", "")
            finally:
                if vm.returncode is None:
                    vm.kill()
                    vm.wait(timeout=5)


def main():
    if not __debug__ or platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("requires Linux x86_64 and enabled assertions")
    if os.getuid() == 0 or not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise RuntimeError("requires non-root KVM access")
    release = platform.release()
    kernel = next((p for p in (Path("/boot") / ("vmlinuz-" + release),
                               Path("/usr/lib/modules") / release / "vmlinuz") if os.access(p, os.R_OK)), None)
    if kernel is None:
        raise RuntimeError(f"no readable local kernel for {release}")
    print("host", platform.system(), platform.machine(), release, "uid", os.getuid(), flush=True)
    print("CPU", next(line.split(":", 1)[1].strip() for line in
                      Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")), flush=True)
    filesystem = subprocess.check_output(["stat", "-f", "-c", "%T", HERE], text=True).strip()
    if filesystem in ("tmpfs", "ramfs"):
        raise RuntimeError("disk-backed workspace required")
    print("host filesystem", filesystem, flush=True)
    subprocess.run(["qemu-system-x86_64", "--version"], check=True)
    with TemporaryDirectory(dir=HERE) as tmp:
        work = Path(tmp)
        (work / "kernel").symlink_to(kernel)
        initramfs(work, modules())
        for path in (kernel, HERE / "worker", work / "initramfs"):
            print(path.name, hashlib.sha256(path.read_bytes()).hexdigest(), flush=True)
        blank = work / "blank.raw"
        with blank.open("xb") as f:
            f.truncate(32 * 1024 * 1024)
        subprocess.run([shutil.which("mke2fs") or "/sbin/mke2fs", "-q", "-t", "ext4", "-F",
                        "-E", "lazy_itable_init=0,lazy_journal_init=0", blank], check=True)
        run_suite(work, boot, "x86_64")
        print("QMP query-kvm present=true enabled=true on every boot")


if __name__ == "__main__":
    main()
