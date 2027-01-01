"""The archived synthetic measurements must cover the entire controller matrix."""
import unittest
import subprocess
import sys
from unittest.mock import patch

from accept import HERE, read_report, scale, verify_scale, verify_live


class Qualification(unittest.TestCase):
    def setUp(self):
        self.path = HERE / "evidence/merged/amd64.scale.json"
        self.doc = read_report(self.path)

    def test_full(self):
        verify_scale(self.doc, "x86_64")

    def test_machine(self):
        with self.assertRaisesRegex(ValueError, "machine"):
            verify_scale(self.doc, "aarch64")
        with self.assertRaisesRegex(ValueError, "machine"):
            verify_live(self.path, "aarch64", "0" * 64)

    def test_source(self):
        self.doc["sources"]["lanes/C/control.blood"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "sources"):
            verify_scale(self.doc, "x86_64")

    def test_missing_soak(self):
        self.doc["results"].pop("soak-10000")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            verify_scale(self.doc, "x86_64")

    def test_insufficient_cycles(self):
        self.doc["results"]["spread-10000"][0]["cycles"] = 1
        with self.assertRaisesRegex(ValueError, "workload"):
            verify_scale(self.doc, "x86_64")

    def test_previous_binary_cannot_qualify(self):
        old = subprocess.run([sys.executable, "-B", HERE.parent / "g1/check.py", "--reports",
                              HERE / "evidence/c10", "--require-current", "--single", "amd64"],
                             capture_output=True, text=True)
        self.assertNotEqual(old.returncode, 0)
        self.assertIn("wrong staged sources", old.stdout + old.stderr)

    def test_merged_runs_never_qualify(self):
        root = HERE / "evidence/merged"
        sha = read_report(root / "amd64.q.json")["gates"]["amd64"]["native"]["artifact"]["sha256"]
        for profile in ("smoke", "stalls"):
            path = root / f"amd64.{profile}.json"
            doc = read_report(path)
            self.assertEqual(doc["profile"], profile)
            self.assertFalse(doc["qualifies_72h"])
            for name in ("gate.py", "endurance.py"):
                self.assertEqual(doc["harness"][name], scale.digest(HERE / "endurance" / name))
            self.check_short_run(path, sha)

    def test_recorded_smokes_never_qualify(self):
        previous = HERE / "evidence/review"
        sha = read_report(previous / "amd64.q.json")["gates"]["amd64"]["native"]["artifact"]["sha256"]
        for profile in ("smoke", "stalls"):
            self.check_short_run(previous / f"amd64.{profile}.json", sha)
        q = read_report(HERE / "evidence/c10/amd64.q.json")
        sha = q["gates"]["amd64"]["native"]["artifact"]["sha256"]
        for name in ("smoke", "disk-smoke"):
            with self.subTest(name=name):
                path = HERE / f"endurance/evidence/{name}.json"
                self.check_short_run(path, sha)

    def check_short_run(self, path, sha):
        gate = [sys.executable, "-B", HERE / "endurance/gate.py", path, "--sha256", sha]
        subprocess.run(gate, check=True, capture_output=True)
        rejected = subprocess.run(gate + ["--require-acceptance"], capture_output=True, text=True)
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("not the 72 hour acceptance", rejected.stdout)

    def test_live_gate_requires_full_duration_and_binary(self):
        with patch("accept.read_report", return_value={
            "host": {"machine": "x86_64"},
            "harness": {name: "a" for name in ("gate.py", "endurance.py")},
        }), patch("accept.scale.digest", return_value="a"), patch("accept.subprocess.run") as run:
            verify_live(self.path, "x86_64", "b" * 64)
            self.assertEqual(run.call_args.args[0][-3:], ["--sha256", "b" * 64, "--require-acceptance"])
            self.assertTrue(run.call_args.kwargs["check"])
