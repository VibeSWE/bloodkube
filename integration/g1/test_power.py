"""Negative controls for the C8 evidence. No KVM required for replay."""
from copy import deepcopy
import unittest

from boot import HERE
from check import check_boot, check_log, read_report
from power import check_candidate, check_power_log


class PowerRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = HERE.parent / "c/evidence/c8"
        cls.report = read_report(root / "amd64.power.json")
        cls.guest = read_report(root / "amd64.json")
        cls.native = read_report(root / "amd64.q.json")["gates"]["amd64"]["native"]
        cls.power_log = (root / "amd64.power.log").read_text().splitlines()
        cls.log = (root / "amd64.q.log").read_text().splitlines()

    def test_candidate(self):
        check_boot("amd64", self.guest, self.native)
        check_log("amd64", self.guest, self.log)
        check_candidate(self.report, self.guest, self.native)
        check_power_log(self.report, self.power_log)
        with self.assertRaises(ValueError):
            check_power_log(self.report, self.power_log[:-1])
        for index in range(1, 4):
            self.assertIn(f"PASS supervisor loss {index} stale UID rejected", self.log)

    def test_negative_controls(self):
        for fault in ("omitted", "wrong commit", "no kill", "clean disk", "no dirty write",
                      "stale UID", "binary", "duplicate boot", "missing route"):
            with self.subTest(fault=fault):
                doc = deepcopy(self.report)
                cases = doc["cases"]
                cut, recovery = cases[-1]["cold_boots"]
                if fault == "omitted":
                    cases.pop()
                elif fault == "wrong commit":
                    cut["stable"] = cut["discarded"]
                elif fault == "no kill":
                    cut["exit"] = 0
                elif fault == "clean disk":
                    cut["unclean"] = False
                elif fault == "no dirty write":
                    cut["dirty"] = 0
                elif fault == "stale UID":
                    recovery["transcript"][-1] = "OUT uid=u6 marker=u6 config=guest-config"
                elif fault == "binary":
                    doc["artifact"]["sha256"] = "0" * 64
                elif fault == "duplicate boot":
                    cases[-1]["cold_boots"][1] = cases[-2]["cold_boots"][1]
                else:
                    recovery["events"] = [s for s in recovery["events"] if not s.startswith("peer ")]
                with self.assertRaises(ValueError):
                    check_candidate(doc, self.guest, self.native)
