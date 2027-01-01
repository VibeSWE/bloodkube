"""Native KVM guests for the disposable test fixtures. No emulation or host changes."""
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess as sp

# QEMU suffix, machine, console, ELF e_machine
MACHINES = {"amd64": ("x86_64", "pc", "ttyS0", 62),
            "arm64": ("aarch64", "virt,gic-version=host", "ttyAMA0", 183)}
UNPACK = {".zst": "zstd", ".xz": "xz", ".gz": "gzip"}


class Host:
    def __init__(self, machine=None, env=os.environ):
        machine = machine or platform.machine()
        self.arch = next((a for a, m in MACHINES.items() if m[0] == machine), None)
        if not self.arch:
            raise SystemExit(f"expected a native amd64 or arm64 host, not {machine}")
        self.cpu, self.machine, self.console, self.elf = MACHINES[self.arch]
        # Keep the recorded amd64 kernel. ARM hosts use the kernel they booted.
        release = "7.2.11-arch1-1" if self.arch == "amd64" else platform.release()
        named = Path(env.get("KERNEL") or f"/usr/lib/modules/{release}/vmlinuz").absolute()
        self.kernel = named.resolve(strict=True)
        # Take the release from the given path. vmlinuz may link into /boot.
        self.release = env.get("KERNEL_RELEASE") or (
            named.parent.name if named.parent.parent.name == "modules" else None)
        self.module = env.get("VIRTIO_MMIO_MODULE") if self.arch == "arm64" else None
        if self.arch == "arm64" and not self.release:
            raise SystemExit("set KERNEL_RELEASE for a kernel outside /usr/lib/modules/RELEASE")

    def native(self, binary):
        """Reject an executable for any other architecture."""
        with open(binary, "rb") as f:
            head = f.read(20)
        if head[:6] != b"\x7fELF\x02\x01" or int.from_bytes(head[18:20], "little") != self.elf:
            raise SystemExit(f"{binary} is not a native {self.arch} executable")

    def modules(self, root):
        """Stage the guest's missing disk drivers as module-N.ko in load order."""
        if self.arch == "amd64":
            return []  # The PCI disk and ext4 drivers must be built in.
        sources = []
        if self.module:
            sources.append(Path(self.module).resolve(strict=True))
        else:
            for driver in ("virtio_mmio", "virtio_blk", "ext4"):
                lines = sp.check_output(["modprobe", "-C", "/dev/null", "-S", self.release,
                                         "--show-depends", driver], text=True)
                sources += [Path(line.split()[1]) for line in lines.splitlines()
                            if line.startswith("insmod ")]
        names = []
        for i, src in enumerate(dict.fromkeys(sources)):
            dest = Path(root) / f"module-{i}.ko"
            if src.suffix in UNPACK:
                with dest.open("wb") as out:
                    sp.run([UNPACK[src.suffix], "-dc", src], stdout=out, check=True)
            else:
                shutil.copyfile(src, dest)
            magic = sp.check_output(["modinfo", "-F", "vermagic", dest], text=True).split()
            if not magic or magic[0] != self.release:
                raise SystemExit(f"{src} does not match kernel {self.release}")
            names.append(dest.name)
        return names

    def qemu(self, memory, initrd, append, disks):
        """Build the command. Each disk is (serial, -drive source)."""
        # PCI needs more guest drivers on ARM. G1 uses the same MMIO transport.
        device = "virtio-blk-device" if self.arch == "arm64" else "virtio-blk-pci"
        cmd = ["qemu-system-" + self.cpu, "-accel", "kvm", "-cpu", "host",
               "-machine", self.machine, "-m", str(memory), "-nodefaults", "-nic", "none",
               "-display", "none", "-no-reboot", "-serial", "stdio",
               "-kernel", str(self.kernel), "-initrd", str(initrd),
               "-append", f"console={self.console} quiet panic=-1 {append}"]
        for serial, source in disks:
            cmd += ["-drive", f"if=none,id={serial},format=raw,{source}",
                    "-device", f"{device},drive={serial},serial={serial}"]
        return cmd

    def booted(self, log):
        """Require the guest's own uname to match the selected kernel."""
        # systemd can write terminal escapes before the first line it prints.
        rows = re.findall(r"GUEST (\S+) (\S+)\s*$", "\n".join(log), re.M)
        if len(rows) != 1 or rows[0][0] != self.cpu or (
                self.release and rows[0][1] != self.release):
            raise RuntimeError(f"guest {rows} is not {self.cpu} {self.release}")
