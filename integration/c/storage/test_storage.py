"""Controlled sync delays reproduce the archived storage timeouts, with attribution.

Set BK_STORAGE_BINARY to a built bloodkube. Without it only the unit tests run.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scenario  # noqa: E402
from attribution import attribute, parse  # noqa: E402

BINARY = os.environ.get("BK_STORAGE_BINARY")
REVIEW = Path(__file__).resolve().parents[1]/"evidence/review"
HANDSHAKE = "TimeoutError: _ssl.c:1064: The handshake operation timed out"
LOG = """10.0 begin api 5 store.wal 9000 0
19.0 end api 5 store.wal 9000 0
20.0 begin worker 7 hidden 0 0
22.0 begin worker 8 hidden 0 0
23.0 end worker 8 hidden 0 0
30.0 begin api 5 store.wal 0 0
"""


def archived(name):
    return json.loads((REVIEW/f"amd64.{name}-timeout.json").read_text())


class Attribution(unittest.TestCase):
    def test_parse(self):
        rows = parse(LOG)
        self.assertEqual([(r.pid, r.end, r.rc) for r in rows],
                         [(5, 19, 0), (7, 22, None), (8, 23, 0), (5, math.inf, None)])

    def test_covering_sync_is_blamed(self):
        found = attribute(parse(LOG), "api", 10.1, 19)
        self.assertEqual((found["share"], found["injected"], found["targets"]), (1, 1, ["store.wal"]))

    def test_partial_cover_is_not_blamed(self):
        self.assertIsNone(attribute(parse(LOG), "api", 5, 19))

    def test_other_role_is_not_blamed(self):
        self.assertIsNone(attribute(parse(LOG), "worker", 10, 19))

    def test_killed_sync_ends_at_its_retry(self):
        # Without the bound, pid 7 would cover everything after 20.
        self.assertIsNone(attribute(parse(LOG), "worker", 20, 29))

    def test_unfinished_sync_is_reported(self):
        self.assertEqual(attribute(parse(LOG), "api", 31, 46)["unfinished"], 1)


@unittest.skipUnless(BINARY, "BK_STORAGE_BINARY is not set")
class Delays(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Waits dominate, so the isolated nodes can run side by side.
        with ThreadPoolExecutor(len(scenario.SCENARIOS)) as pool:
            rows = pool.map(lambda name: scenario.run(name, BINARY), scenario.SCENARIOS)
            cls.results = dict(zip(scenario.SCENARIOS, rows))
        if os.environ.get("BK_STORAGE_REPORT"):
            Path(os.environ["BK_STORAGE_REPORT"]).write_text(json.dumps(cls.results, indent=1) + "\n")

    def result(self, name):
        row = self.results[name]
        self.assertNotIn("harness_error", row)
        return row

    def survived(self, row):
        self.assertTrue(row["same_server"])
        self.assertTrue(row["durable"])
        self.assertGreaterEqual(row["acked"], 3)

    def test_control_is_not_blamed(self):
        row = self.result("control")
        self.assertIsNone(row["error"])
        self.assertIsNone(row["cause"])
        self.survived(row)

    def test_short_wal_delay_stalls_reads_without_failing(self):
        row = self.result("wal-short")
        self.assertIsNone(row["error"])
        self.assertGreater(row["seconds"], 1.5)
        self.assertEqual(row["cause"]["injected"], 1)
        self.assertFalse(row["uncertain"])
        self.survived(row)

    def test_long_wal_delay_reproduces_the_handshake_timeout(self):
        row = self.result("wal-timeout")
        self.assertEqual(row["error"], HANDSHAKE)
        for name in ("shutdown", "scale", "converge"):
            self.assertIn(HANDSHAKE, archived(name)["error"])
        self.assertEqual((row["cause"]["injected"], row["cause"]["targets"]), (1, ["store.wal"]))
        # The write lost its reply, so it is uncertain and never acknowledged.
        self.assertEqual(row["write_cause"]["injected"], 1)
        self.assertTrue(row["uncertain"])
        self.survived(row)

    def test_same_timeout_without_storage_is_not_blamed(self):
        row = self.result("stopped-server")
        self.assertEqual(row["error"], HANDSHAKE)
        self.assertIsNone(row["cause"])
        self.survived(row)

    def test_short_marker_delay_recovers(self):
        row = self.result("marker-short")
        self.assertIsNone(row["error"])
        self.assertEqual(row["fired"], 1)
        self.assertTrue(row["serving"])

    def test_long_marker_delay_reproduces_the_preflight_timeout(self):
        row = self.result("marker-timeout")
        self.assertEqual(row["error"], scenario.STARTUP)
        self.assertEqual(row["cause"]["injected"], 1)
        # Lane D now names the policy field in the diagnostic. Its default remains 10 seconds.
        self.assertGreaterEqual(row["seconds"], 9.9)
        want = [line.split(" ", 1)[1].replace("poll(&startup, 1, 10000) == 1", scenario.STARTUP) for line in archived("preflight")["diagnostics"]]
        self.assertEqual([line.split(" ", 1)[1] for line in row["diagnostics"][:len(want)]], want)

    def test_long_checkpoint_delay_reproduces_the_start_timeout(self):
        row = self.result("start-stall")
        self.assertEqual(row["error"], "timeout: first start")
        self.assertIn(row["error"], archived("start")["error"])
        self.assertEqual(row["cause"]["injected"], 1)
        self.assertTrue(row["diagnostics"][-1].endswith("stdout=B"), row["diagnostics"])
        self.assertTrue(archived("start")["diagnostics"][-1].endswith("stdout=B"))


if __name__ == "__main__":
    unittest.main()
