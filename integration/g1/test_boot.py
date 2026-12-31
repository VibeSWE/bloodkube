"""Offline regressions for the two guest traces."""
from copy import deepcopy
import unittest

from boot import HERE
from check import check_boot, check_log, read_report


class BootEvidence(unittest.TestCase):
    def setUp(self):
        self.report = read_report(HERE / "evidence/arm64.json")
        q = read_report(HERE / "evidence/arm64.q.json")
        self.artifact = q["gates"]["arm64"]["native"]["artifact"]

    def reject(self, report):
        with self.assertRaises(ValueError):
            check_boot("arm64", report, self.artifact)

    def test_archives(self):
        for arch in ("arm64", "amd64"):
            q = read_report(HERE / f"evidence/{arch}.q.json")
            check_boot(arch, read_report(HERE / f"evidence/{arch}.json"),
                       q["gates"][arch]["native"]["artifact"])

    def test_each_observation_required(self):
        for i, boot in enumerate(self.report["boots"]):
            for j, event in enumerate(boot["events"]):
                with self.subTest(event=event):
                    report = deepcopy(self.report)
                    del report["boots"][i]["events"][j]
                    self.reject(report)

    def test_replayed_boot(self):
        a, b = self.report["boots"]
        b["boot_id"] = a["boot_id"]
        b["events"][0] = "boot restart " + a["boot_id"]
        self.reject(self.report)

    def test_tampered_observations(self):
        for i, value in [(1, "interfaces lo eth0"), (2, "recovered v0 red n2 combined linux/arm64 0.0.28"),
                         (4, "processes 2 3 3"), (5, "loopback 0.0.0.0:443"), (5, "loopback 127.0.0.1:0")]:
            with self.subTest(event=value):
                report = deepcopy(self.report)
                report["boots"][1]["events"][i] = value
                self.reject(report)

    def test_conflicting_results(self):
        for key, value in [("installed_sha256", "0" * 64), ("exit", False), ("exit", "timeout"),
                           ("initramfs", self.report["boots"][0]["initramfs"])]:
            with self.subTest(field=key):
                report = deepcopy(self.report)
                report["boots"][1][key] = value
                self.reject(report)
        self.report["g1"] = "passed"
        self.reject(self.report)

    def test_stale_log(self):
        lines = (HERE / "evidence/arm64.q.log").read_text().splitlines()
        check_log("arm64", self.report, lines)
        with self.assertRaisesRegex(ValueError, "VM events"):
            check_log("arm64", self.report, lines[:-1])

    def test_wrong_candidate(self):
        self.artifact["sha256"] = "0" * 64
        self.reject(self.report)
