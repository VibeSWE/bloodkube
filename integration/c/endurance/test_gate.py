"""Negative controls for the C11 verdict, plateau summary and WAL reader."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from endurance import Histogram, read_wal
from gate import CHURN, HOUR, PROFILES, ROLES, drift, evaluate, plateau


def good(profile="acceptance"):
    p = PROFILES[profile]
    row = dict(count=1000, p50=1, p99=20, p999=30, max=40)
    role = dict(samples=500, warm=400, lives=2, peak_rss_kib=9000, run_growth_kib=10, life_growth_kib=10,
                fds=[9, 10], threads=[1, 1])
    slow = dict(injected_ms=p["slow_s"]*1000, observed_ms=p["slow_s"]*1000 + 20, ack_ms=5, recovery_ms=30)
    names = ("stale_uid_rejected", "api_uid_fence", "data_uid_fence", "watch_target", "acked", "ack_rechecked",
             "ack_wal_checked", "ack_restarts", "clean_slots", "process_sets")
    events = {k: 10 for k in CHURN}
    events.update({k: max(2, int(p["duration"] / period)) for k, period in p["every"].items()})
    checks = {k: 1 for k in names}
    checks.update(acked=100, ack_wal_checked=88, ack_checkpointed=12, watch_target=40,
                  ack_restarts=1 + sum(events[k] for k in ("api", "api_crash", "cold")))
    return dict(schema=1, profile=profile, error=None, completed=True, duration_s=p["duration"],
                elapsed_s=p["duration"] + 1, suspended_s=0, restart_max_s=1,
                events=events,
                latency_ms=dict(steady=row, churn=row, write=row),
                slow=[dict(slow, target=("network", "anchor")[i % 2]) for i in range(events["slow"])],
                checks=checks, wal=dict(rotations=10),
                plateau={k: copy.deepcopy(role) for k in ROLES}, peak_total_rss_kib=30000)


class Gate(unittest.TestCase):
    def test_complete_reports_pass(self):
        for profile in PROFILES:
            self.assertEqual(evaluate(good(profile)), [])

    def test_each_regression_fails(self):
        p = PROFILES["acceptance"]
        cases = {
            "short": lambda r: r.update(duration_s=71*HOUR),
            "ended early": lambda r: r.update(elapsed_s=71*HOUR),
            "suspended": lambda r: r.update(suspended_s=600),
            "error": lambda r: r.update(error="boom"),
            "no shutdown": lambda r: r.update(completed=False),
            "missing crash": lambda r: r["events"].pop("api_crash"),
            "missing churn": lambda r: r["events"].pop("replace"),
            "steady latency": lambda r: r["latency_ms"]["steady"].update(p99=p["steady_p99_ms"] + 1),
            "one slow target": lambda r: [row.update(target="anchor") for row in r["slow"]],
            "missing stall": lambda r: r["slow"].pop(),
            "one lost ack": lambda r: r["checks"].update(ack_wal_checked=87),
            "one extra ack": lambda r: r["checks"].update(ack_checkpointed=13),
            "missing restart probe": lambda r: r["checks"].update(ack_restarts=1),
            "missing endpoint probe": lambda r: r["checks"].update(watch_target=39),
            "no run growth": lambda r: r["plateau"]["worker"].update(run_growth_kib=None),
            "no process growth": lambda r: r["plateau"]["server"].update(life_growth_kib=None),
            "slow fault never fired": lambda r: r["slow"][0].update(observed_ms=3),
            "stall outlived fault": lambda r: r["slow"][0].update(observed_ms=60000),
            "unchecked acks": lambda r: r["checks"].update(ack_wal_checked=0),
            "unchecked UIDs": lambda r: r["checks"].pop("data_uid_fence"),
            "no rotation": lambda r: r["wal"].update(rotations=0),
            "fd leak": lambda r: r["plateau"]["server"].update(fds=[9, 20]),
            "thread leak": lambda r: r["plateau"]["server"].update(threads=[1, 2]),
            "process growth": lambda r: r["plateau"]["server"].update(life_growth_kib=9*1024),
            "run growth": lambda r: r["plateau"]["worker"].update(run_growth_kib=9*1024),
            "no long life": lambda r: r["plateau"]["supervisor"].update(lives=0),
            "missing role": lambda r: r["plateau"].pop("sandbox"),
            "slow restart": lambda r: r.update(restart_max_s=60),
        }
        for name, change in cases.items():
            with self.subTest(name):
                report = good()
                change(report)
                self.assertTrue(evaluate(report))

    def test_plateau_separates_leak_from_warmup(self):
        def rows(anon):
            return [(t, t, (7, 1), 9000, anon(t), 9, 1) for t in range(200)]
        flat = plateau(rows(lambda t: min(t, 20)*1000), 20, 20, 50)
        leak = plateau(rows(lambda t: t*1000), 20, 20, 50)
        self.assertEqual(flat["life_growth_kib"], 0)
        self.assertGreater(leak["life_growth_kib"], 100000)
        self.assertEqual(drift([5]), 0)

    def test_histogram_never_understates(self):
        h = Histogram()
        for ms in range(1, 1001):
            h.add(ms)
        self.assertTrue(990 <= h.quantile(.99) <= 990*1.05)
        self.assertEqual(h.summary()["max"], 1000)

    def test_wal_reader_stops_at_torn_tail(self):
        def frame(rv):
            event = dict(action="ADDED", obj=dict(rv=rv, uid=f"u{rv}"))
            body = json.dumps(dict(command=dict(value=json.dumps(event)))).encode()
            return len(body).to_bytes(8, "little") + bytes(8) + body
        with tempfile.TemporaryDirectory() as tmp:
            wal = Path(tmp)/"wal"
            wal.write_bytes(frame(1) + frame(2) + frame(3)[:-1])
            self.assertEqual((read_wal(wal)[0], list(read_wal(wal)[1])), (0, [1, 2]))
            image = b'{"revision":40}'
            wal.write_bytes((0x324b434150414b42).to_bytes(8, "little") + len(image).to_bytes(8, "little")
                            + bytes(8) + image + frame(41))
            self.assertEqual((read_wal(wal)[0], list(read_wal(wal)[1])), (40, [41]))


if __name__ == "__main__":
    unittest.main()
