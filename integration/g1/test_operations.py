"""C10 archive replay and rejection controls. No VM or live service needed."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from boot import HERE
from check_log import read_report
from operations_evidence import check_operations

ARCHIVE = HERE.parent / "c/evidence/c10"


class Operations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ARCHIVE, self.root, dirs_exist_ok=True)
        native = read_report(self.root / "amd64.q.json")["gates"]["amd64"]["native"]
        self.sha = native["artifact"]["sha256"]

    def verify(self):
        check_operations(self.root, "amd64", self.sha)

    def change(self, suite, transform):
        path = self.root / f"amd64.{suite}.log"
        data = path.read_text()
        altered = transform(data)
        self.assertNotEqual(data, altered)
        path.write_text(altered)
        # Even consistent log digests must not excuse missing checks.
        report = path.with_suffix(".json")
        meta = read_report(report)
        meta["log_sha256"] = sha256(path.read_bytes()).hexdigest()
        report.write_text(json.dumps(meta))

    def test_complete(self):
        self.verify()

    def test_single_archive_cannot_pass_pair(self):
        result = subprocess.run([sys.executable, "-B", HERE / "check.py", "--reports",
                                 self.root, "--require-c10"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("missing native arm64 evidence", result.stderr)

    def test_candidate_mismatch(self):
        self.sha = "0" * 64
        with self.assertRaisesRegex(ValueError, "wrong operations binary"):
            self.verify()

    def test_changed_log(self):
        (self.root / "amd64.ops.log").write_text("PASS")
        with self.assertRaisesRegex(ValueError, "log mismatch"):
            self.verify()

    def test_no_upgrade(self):
        self.change("upgrade", lambda s: s.replace("PASS C8 upgrade", "SKIP C8 upgrade"))
        with self.assertRaisesRegex(ValueError, "upgrade event"):
            self.verify()

    def test_missing_recovery(self):
        self.change("wal", lambda s: s.replace("append failed ", "append control "))
        with self.assertRaisesRegex(ValueError, "WAL"):
            self.verify()

    def test_boot_reuse(self):
        def reuse(s):
            ids = [line.split()[-1] for line in s.splitlines() if line.startswith("PASS linger")]
            return s.replace(ids[-1], ids[0])
        self.change("linger", reuse)
        with self.assertRaisesRegex(ValueError, "reused systemd boot"):
            self.verify()

    def test_missing_pressure(self):
        self.change("pressure", lambda s: s.replace("rotations=5", "rotations=1"))
        with self.assertRaisesRegex(ValueError, "pressure event"):
            self.verify()
