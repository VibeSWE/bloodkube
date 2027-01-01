"""Host checks for the KVM fixtures. ARM cases inspect configuration only, never run a guest."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[2] / "lanes/A/power"))
import kvm


class Config(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.kernel = self.root / "modules/7.3.0-test/vmlinuz"
        self.kernel.parent.mkdir(parents=True)
        self.kernel.touch()
        self.env = {"KERNEL": str(self.kernel)}

    def host(self, machine, **env):
        return kvm.Host(machine, {**self.env, **env})

    def test_machines(self):
        disks = [("home", "file=a"), ("backup", "file=b")]
        for machine, console, device in [("x86_64", "ttyS0", "virtio-blk-pci"),
                                         ("aarch64", "ttyAMA0", "virtio-blk-device")]:
            cmd = self.host(machine).qemu(512, "ramfs", "-- x", disks)
            self.assertEqual(cmd[0], "qemu-system-" + machine)
            self.assertEqual(cmd[cmd.index("-accel") + 1], "kvm")
            self.assertEqual(cmd[cmd.index("-nic") + 1], "none")
            self.assertIn(f"console={console} ", cmd[cmd.index("-append") + 1])
            self.assertEqual([a for a in cmd if a.startswith("virtio-blk")],
                             [f"{device},drive={n},serial={n}" for n in ("home", "backup")])
        with self.assertRaises(SystemExit):
            self.host("riscv64")

    def test_release(self):
        self.assertEqual(self.host("aarch64").release, "7.3.0-test")
        boot = self.root / "Image"
        boot.touch()
        with self.assertRaisesRegex(SystemExit, "KERNEL_RELEASE"):
            self.host("aarch64", KERNEL=str(boot))
        self.assertEqual(self.host("aarch64", KERNEL=str(boot), KERNEL_RELEASE="r").release, "r")
        # The module path comes from the named kernel even when it is a link.
        self.kernel.unlink()
        self.kernel.symlink_to(boot)
        self.assertEqual(self.host("aarch64").release, "7.3.0-test")

    def test_foreign_binary(self):
        binary = self.root / "elf"
        for machine, good, bad in [("x86_64", 62, 183), ("aarch64", 183, 62)]:
            host = self.host(machine)
            head = b"\x7fELF\x02\x01" + bytes(12)
            binary.write_bytes(head + good.to_bytes(2, "little"))
            host.native(binary)
            binary.write_bytes(head + bad.to_bytes(2, "little"))
            with self.assertRaisesRegex(SystemExit, "not a native"):
                host.native(binary)

    def test_guest_identity(self):
        host = self.host("aarch64")
        host.booted(["noise", "GUEST aarch64 7.3.0-test"])
        host.booted(["\x1b[0m\x1b[JGUEST aarch64 7.3.0-test"])
        for log in ([], ["GUEST x86_64 7.3.0-test"], ["GUEST aarch64 other"]):
            with self.assertRaises(RuntimeError):
                host.booted(log)

    def test_modules(self):
        src = self.root / "virtio_mmio.ko"
        src.write_bytes(b"module")
        listed = {"virtio_mmio": f"insmod {src} \n", "virtio_blk": "builtin virtio_blk\n",
                  "ext4": "builtin ext4\n"}
        magic = "7.3.0-test SMP"

        def output(cmd, **_):
            return magic if cmd[0] == "modinfo" else listed[cmd[-1]]

        with patch.object(kvm.sp, "check_output", side_effect=output):
            self.assertEqual(self.host("x86_64").modules(self.root), [])
            for env in ({}, {"VIRTIO_MMIO_MODULE": str(src)}):
                self.assertEqual(self.host("aarch64", **env).modules(self.root), ["module-0.ko"])
                self.assertEqual((self.root / "module-0.ko").read_bytes(), b"module")
            magic = "other SMP"
            with self.assertRaisesRegex(SystemExit, "does not match"):
                self.host("aarch64").modules(self.root)


if __name__ == "__main__":
    unittest.main()
