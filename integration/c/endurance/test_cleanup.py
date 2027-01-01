"""Cleanup checks: the mount comparison, the volume marker and failure reports.

The evidence in fail-marker.json has an empty assertion from this code.
"""
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
from unittest import mock

import endurance
from endurance import Node, check_mounts, describe, mount_table

STATE = "/var/tmp/bk/node"
BASE = """\
20 1 0:20 / / rw,relatime - btrfs /dev/x rw
21 20 0:21 / /var/tmp rw shared:4 master:2 - tmpfs tmpfs rw
22 20 0:22 / /run/pod\\040a rw - tmpfs tmpfs rw,size=1k
23 20 0:23 / /proc rw - proc proc rw
"""


def without(ident):
    return "".join(line for line in BASE.splitlines(True) if not line.startswith(f"{ident} "))


class Mounts(unittest.TestCase):
    def check(self, text):
        return check_mounts(mount_table(BASE), mount_table(text), STATE)

    def test_unchanged(self):
        self.assertFalse(self.check(BASE))
        self.assertFalse(self.check(BASE.replace("size=1k", "size=2k").replace(" master:2", "")))

    def test_host_removal_is_returned(self):
        self.assertEqual([m[3] for m in self.check(without(22))], ["/run/pod a"])

    def test_leak_fails(self):
        for point in (STATE + "/workload/root/data", "/run/elsewhere"):
            extra = f"30 20 0:30 / {point} rw - tmpfs tmpfs rw\n"
            with self.assertRaisesRegex(AssertionError, "left behind"):
                self.check(BASE + extra)
            # The old count was equal here, so it missed this leak.
            with self.assertRaisesRegex(AssertionError, "left behind"):
                self.check(without(22) + extra)

    def test_altered_mount_fails(self):
        for old, new in (("/run/pod\\040a rw", "/run/pod\\040a ro"), ("22 20 0:22", "22 20 0:99"), ("22 20", "40 20")):
            with self.assertRaisesRegex(AssertionError, "left behind"):
                self.check(BASE.replace(old, new))

    def test_mounts_in_use_must_remain(self):
        for ident in (20, 21, 23):
            with self.assertRaisesRegex(AssertionError, "in use"):
                self.check(without(ident))
        inside = BASE + f"24 21 0:24 / {STATE}/x rw - tmpfs tmpfs rw\n"
        with self.assertRaisesRegex(AssertionError, "in use"):
            check_mounts(mount_table(inside), mount_table(BASE), STATE)


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.node = node = Node.__new__(Node)
        node.root = Path(temp.name)
        node.work = node.root/"workload"
        (node.work/"claim").mkdir(parents=True)
        (node.work/"claim/marker").write_text("u6")
        (node.work/"journal").write_text(json.dumps(dict(generation=1)))
        (node.work/"exit-1").touch()
        node.slot_names, node.marker = None, "u6"
        node.mounts = mount_table(Path("/proc/self/mountinfo").read_text())
        node.count, node.emit = mock.Mock(), mock.Mock()

    def test_clean(self):
        self.node.clean_files()
        self.node.count.assert_called_with("clean_slots")

    def test_retention_window(self):
        work = self.node.work
        for i in range(2, 34):
            (work/f"exit-{i}").touch()
        (work/"journal").write_text(json.dumps(dict(generation=33)))
        with self.assertRaisesRegex(AssertionError, "unexpected .*exit-1"):
            self.node.clean_files()
        (work/"exit-1").unlink()
        self.node.clean_files()
        (work/"exit-5").rename(work/"exit-1")
        with self.assertRaisesRegex(AssertionError, "missing .*exit-5"):
            self.node.clean_files()

    def test_changed_marker_fails_with_both_values(self):
        for value in ("u7", ""):
            (self.node.work/"claim/marker").write_text(value)
            with self.assertRaisesRegex(AssertionError, f"volume marker u6 became {value}$"):
                self.node.clean_files()

    def test_missing_marker_fails(self):
        (self.node.work/"claim/marker").unlink()
        with self.assertRaises(FileNotFoundError):
            self.node.clean_files()

    def test_host_removal_is_recorded_once_without_its_path(self):
        row = (10**9, 1, "0:1", "/run/secret-name", "rw", "tmpfs")
        self.node.mounts = self.node.mounts | {row}
        self.node.clean_files()
        self.node.clean_files()
        self.node.emit.assert_called_once_with("host_unmounts", types=["tmpfs"])

    def test_bare_assertion_names_its_source(self):
        with mock.patch.object(endurance, "check_mounts", side_effect=AssertionError):
            try:
                self.node.clean_files()
            except AssertionError as error:
                text = describe(error)
        self.assertIn("check_mounts(self.mounts, now, self.root)", text)
        self.assertRegex(text, r"at clean_files:\d+$")


# Runs as root of a user namespace that stands in for the host.
HOST = """
import os, subprocess as sp, sys
gone, leak = sys.argv[1:3]
for path in (gone, leak):
    os.mkdir(path)
sp.check_call(["mount", "-t", "tmpfs", "x", gone])
child = sp.Popen(["unshare", "-Urnpf", "--mount-proc", sys.executable, "-B", "-c", sys.argv[3], gone, leak],
                 stdin=sp.PIPE, stdout=sp.PIPE, text=True)
assert child.stdout.readline() == "ready\\n"
sp.check_call(["umount", gone])
os.rmdir(gone)
child.stdin.write("\\n")
child.stdin.close()
print(child.stdout.read(), end="")
sys.exit(child.wait())
"""
# Runs in the same namespaces as the harness.
INNER = """
import subprocess as sp, sys
from pathlib import Path
from endurance import check_mounts, mount_table
gone, leak = sys.argv[1:]
read = lambda: Path("/proc/self/mountinfo").read_text()
before = read()
assert sp.run(["umount", gone], stderr=sp.DEVNULL).returncode, "inherited mount was not locked"
print("ready", flush=True)
sys.stdin.readline()
after = read()
assert gone not in after
lost = check_mounts(mount_table(before), mount_table(after), Path(leak)/"node")
assert gone in {m[3] for m in lost}, lost
sp.check_call(["mount", "-t", "tmpfs", "x", leak])
try:
    check_mounts(mount_table(before), mount_table(read()), Path(leak).parent/"node")
except AssertionError as error:
    assert leak in str(error)
    print("verified")
"""


class Kernel(unittest.TestCase):
    def test_host_rmdir_detaches_an_inherited_mount(self):
        if sp.run(["unshare", "-Urm", "true"], capture_output=True).returncode:
            self.skipTest("unprivileged user namespaces required")
        with tempfile.TemporaryDirectory() as temp:
            out = sp.run(["unshare", "-Urm", sys.executable, "-B", "-c", HOST, temp + "/gone", temp + "/leak", INNER],
                         env=os.environ | dict(PYTHONPATH=str(Path(__file__).parent)),
                         capture_output=True, text=True, timeout=60)
            self.assertEqual((out.returncode, out.stdout), (0, "verified\n"), out.stderr)


if __name__ == "__main__":
    unittest.main()
