"""Check C7's archived single-target evidence independently of the G1 pair."""
from copy import deepcopy
import unittest

from boot import HERE
from check import check_boot, check_log, read_report


class ColdRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = HERE.parent / "c/evidence/c7"
        cls.report = read_report(root / "amd64.json")
        cls.native = read_report(root / "amd64.q.json")["gates"]["amd64"]["native"]
        cls.log = (root / "amd64.q.log").read_text().splitlines()

    def test_candidate(self):
        self.assertEqual(len(self.report["cold_boots"]), 2)
        check_boot("amd64", self.report, self.native)
        check_log("amd64", self.report, self.log)
        self.assertIn("PASS cold supervisor recovery preserved WAL, Pod, endpoint and claim", self.log)

    def test_invalid_recovery(self):
        for part in ("marker", "boot", "peer", "binary", "exec"):
            with self.subTest(part=part):
                report = deepcopy(self.report)
                seed, resume = report["cold_boots"]
                if part == "marker":
                    resume["events"][-3] = "persistent marker=0"
                elif part == "boot":
                    resume["boot_id"] = seed["boot_id"]
                    resume["events"][0] = "boot resume " + seed["boot_id"]
                elif part == "peer":
                    resume["events"] = [row for row in resume["events"] if not row.startswith("peer ")]
                elif part == "binary":
                    resume["installed_sha256"] = "0" * 64
                else:
                    resume["transcript"][-1] = "OUT uid=u6 marker=lost config=guest-config"
                with self.assertRaises(ValueError):
                    check_boot("amd64", report, self.native)
