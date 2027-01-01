"""Thresholds and verdict for C11 reports. Pure, so stored evidence can be re-judged.

python3 -B gate.py REPORT [--sha256 DIGEST] [--require-acceptance]
"""
import argparse
import json
from pathlib import Path
import sys

HOUR = 3600
SCHEMA = 1
ROLES = ("supervisor", "server", "worker", "anchor", "network", "sandbox")
CHURN = ("replace", "service", "scale", "recreate")

# Seconds, milliseconds and MiB. `every` is the schedule of each injected event.
COMMON = dict(steady_p99_ms=250, steady_max_ms=2000, churn_max_ms=8000, write_p99_ms=500,
              slow_overrun_ms=2500, slow_recovery_ms=2000, restart_max_s=15,
              fd_growth=4, thread_growth=0, role_rss_mib=128, total_rss_mib=384)
PROFILES = {
    "smoke": COMMON | dict(
        # Smoke checks the mechanism on shared hosts. Only acceptance judges latency strictly.
        steady_p99_ms=1000, steady_max_ms=5000, write_p99_ms=1500, slow_recovery_ms=5000,
        duration=60, interval=.4, write_interval=.1, sample_every=0, warmup=8, age_warmup=3,
        slow_s=1.5, growth_mib=16, min_samples=5, min_life_samples=3, rotations=0,
        every=dict(slow=12, worker=10, worker_crash=28, api=16, api_crash=20, cold=24)),
    "acceptance": COMMON | dict(
        duration=72*HOUR, interval=15, write_interval=.5, sample_every=60, warmup=2*HOUR, age_warmup=HOUR,
        slow_s=5, growth_mib=8, min_samples=100, min_life_samples=60, rotations=4,
        every=dict(slow=HOUR/2, worker=HOUR, worker_crash=6*HOUR, api=4*HOUR, api_crash=6*HOUR, cold=12*HOUR)),
}

# Use full-length stalls on the short schedule before committing both hosts
# to 72 hours. This profile can never satisfy --require-acceptance.
PROFILES["stalls"] = PROFILES["smoke"] | dict(
    duration=90, slow_s=PROFILES["acceptance"]["slow_s"],
    slow_recovery_ms=PROFILES["acceptance"]["slow_recovery_ms"],
    every=dict(slow=24, worker=20, worker_crash=36, api=28, api_crash=40, cold=48))


def median(values):
    values = sorted(values)
    return values[len(values)//2]


def drift(values):
    """Median of the last quarter less the median of the first quarter."""
    n = max(1, len(values)//4)
    return median(values[-n:]) - median(values[:n])


def plateau(samples, warmup, age_warmup, minimum):
    """Summarize (elapsed, process age, incarnation, rss KiB, anon KiB, fds, threads)."""
    warm = [s for s in samples if s[0] >= warmup]
    lives = {}
    for s in warm:
        if s[1] >= age_warmup:
            lives.setdefault(s[2], []).append(s)
    lives = [v for v in lives.values() if len(v) >= minimum]
    return dict(samples=len(samples), warm=len(warm), lives=len(lives),
                peak_rss_kib=max((s[3] for s in samples), default=0),
                run_growth_kib=drift([s[4] for s in warm]) if warm else None,
                life_growth_kib=max((drift([s[4] for s in v]) for v in lives), default=None),
                fds=[min((s[5] for s in warm), default=0), max((s[5] for s in warm), default=0)],
                threads=[min((s[6] for s in warm), default=0), max((s[6] for s in warm), default=0)])


def evaluate(r):
    """Return every unmet condition. Limits come from this file, never from the report."""
    p = PROFILES[r["profile"]]
    bad = []

    def need(ok, text):
        if not ok:
            bad.append(text)

    need(r["schema"] == SCHEMA, "unknown schema")
    need(r["error"] is None, f"run error: {r['error']}")
    need(r["completed"], "run did not reach clean shutdown")
    need(r["elapsed_s"] >= r["duration_s"], "run ended early")
    need(r["profile"] != "acceptance" or r["duration_s"] >= p["duration"], "acceptance needs 72 hours")
    need(abs(r["suspended_s"]) < 5, "host suspended during the run")

    for kind, period in p["every"].items():
        want = max(1, int(.8 * r["duration_s"] / period))
        need(r["events"].get(kind, 0) >= want, f"{kind}: {r['events'].get(kind, 0)} events, need {want}")
    for kind in CHURN:
        need(r["events"].get(kind, 0) > 0, f"no {kind} churn")
    need(r["restart_max_s"] <= p["restart_max_s"], f"slowest restart {r['restart_max_s']} s")

    lat = r["latency_ms"]
    for phase, field, limit in (("steady", "p99", "steady_p99_ms"), ("steady", "max", "steady_max_ms"),
                                ("churn", "max", "churn_max_ms"), ("write", "p99", "write_p99_ms")):
        row = lat.get(phase, {"count": 0})
        need(row["count"] >= 20, f"too few {phase} latency samples")
        if row["count"]:
            need(row[field] <= p[limit], f"{phase} {field} {row[field]} ms exceeds {p[limit]}")
    need(len(r["slow"]) == r["events"].get("slow"), "missing or extra stall observation")
    need({s["target"] for s in r["slow"]} == {"network", "anchor"}, "slow actuator must hit both targets")
    for s in r["slow"]:
        need(s["observed_ms"] >= .5 * s["injected_ms"], f"slow injection not observed: {s}")
        need(s["observed_ms"] <= s["injected_ms"] + p["slow_overrun_ms"], f"API stall outlived injection: {s}")
        need(s["recovery_ms"] <= p["slow_recovery_ms"], f"slow recovery: {s}")
        need(s["injected_ms"] >= 950 * p["slow_s"], f"short injection: {s}")

    c = r["checks"]
    for name in ("stale_uid_rejected", "api_uid_fence", "data_uid_fence", "watch_target", "acked",
                 "ack_rechecked", "ack_wal_checked", "ack_restarts", "clean_slots", "process_sets"):
        need(c.get(name, 0) > 0, f"check never ran: {name}")
    # A restart check also runs once at clean shutdown. Acknowledgements
    # are consumed exactly once, either in a live frame or a later checkpoint.
    expected = 1 + sum(r["events"].get(k, 0) for k in ("api", "api_crash", "cold"))
    need(c.get("ack_restarts") == expected, f"expected {expected} durability checks")
    checked = c.get("ack_wal_checked", 0) + c.get("ack_checkpointed", 0)
    need(checked == c.get("acked"), f"accounted for {checked} of {c.get('acked')} acknowledgements")
    need(c.get("watch_target") == sum(r["events"].get(k, 0) for k in CHURN),
         "churn and observed endpoint counts differ")
    need(r["wal"]["rotations"] >= p["rotations"], f"{r['wal']['rotations']} WAL rotations, need {p['rotations']}")
    need(set(r["plateau"]) == set(ROLES), "missing process role")
    for role, s in r["plateau"].items():
        need(s["samples"] >= s["warm"], f"{role}: inconsistent sample counts")
        need(s["run_growth_kib"] is not None, f"{role}: no run growth measurement")
        need(not s["lives"] or s["life_growth_kib"] is not None, f"{role}: incomplete process growth measurement")
        need(s["warm"] >= p["min_samples"], f"{role}: only {s['warm']} warm samples")
        need(s["peak_rss_kib"] <= p["role_rss_mib"] * 1024, f"{role}: RSS {s['peak_rss_kib']} KiB")
        need(s["fds"][1] - s["fds"][0] <= p["fd_growth"], f"{role}: FD range {s['fds']}")
        need(s["threads"][1] - s["threads"][0] <= p["thread_growth"], f"{role}: threads {s['threads']}")
        for span in ("run", "life"):
            growth = s[span + "_growth_kib"]
            need(growth is None or growth <= p["growth_mib"] * 1024, f"{role}: {span} growth {growth} KiB")
    for role in ("supervisor", "server"):
        need(r["plateau"].get(role, {}).get("lives", 0) > 0, f"{role}: no process lived long enough to judge")
    need(r["peak_total_rss_kib"] <= p["total_rss_mib"] * 1024, f"total RSS {r['peak_total_rss_kib']} KiB")
    return bad


def main():
    args = argparse.ArgumentParser()
    args.add_argument("report", type=Path)
    args.add_argument("--sha256")
    args.add_argument("--require-acceptance", action="store_true")
    a = args.parse_args()
    report = json.loads(a.report.read_text())
    bad = evaluate(report)
    if a.sha256 and report["binary"]["sha256"] != a.sha256:
        bad.append("report belongs to another binary")
    if a.require_acceptance and report["profile"] != "acceptance":
        bad.append(f"{report['profile']} run is not the 72 hour acceptance")
    if a.require_acceptance and report["host"]["state_fs"] in ("tmpfs", "ramfs", "overlay"):
        bad.append("state was not on a persistent filesystem")
    print(json.dumps(dict(verdict="fail" if bad else "pass", profile=report["profile"], failures=bad)))
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
