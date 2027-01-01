"""Cross-check C10 native operations transcripts against the verified Q binary."""
import hashlib
import re
from uuid import UUID

from boot import require
from check_log import read_report

COMBINED = ("operations", "ops", "upgrade", "linger")
STANDALONE = ("enrollment", "pressure", "wal")
RESTORED = "PASS restored on a clean host with a new disk, and started again at the next boot"


def check_wal(arch, lines):
    base = "cached partial written synced ack failed control"
    expected = [(name, point) for name, points in (
        ("append", base), ("rotation", base + " copied stable renamed durable"))
        for point in points.split()]
    cuts = []
    for line in lines:
        if not line.startswith(("append ", "rotation ")):
            continue
        row = re.fullmatch(r"(append|rotation) (\w+) flushes [1-9]\d* volatile writes (\d+) retry (ok|duplicate)", line)
        require(row is not None, "malformed WAL cut")
        kind, point, dirty, retry = row.groups()
        if point == "cached":
            require(int(dirty) > 0, "no volatile write")
        if point != "written":
            committed = point in ("synced", "ack", "failed")
            require((retry == "duplicate") == committed, f"wrong WAL retry at {point}")
        cuts.append((kind, point))
    require(cuts == expected, "missing or repeated WAL cut")
    require(f"18 VM cuts + 18 recovery boots passed on native {arch}" in lines, "wrong WAL target")


def check_operations(root, arch, candidate):
    for suite in (*COMBINED, *STANDALONE):
        meta = read_report(root / f"{arch}.{suite}.json")
        log = (root / f"{arch}.{suite}.log").read_bytes()
        require(meta["arch"] == arch and meta["suite"] == suite and type(meta["exit"]) is int
                and meta["exit"] == 0, f"wrong target or failed {suite}")
        require(meta["candidate"] == (candidate if suite in COMBINED else None), f"wrong {suite} binary")
        require(hashlib.sha256(log).hexdigest() == meta["log_sha256"], f"{suite} log mismatch")
        lines = log.decode().splitlines()

        def once(pattern):
            require(sum(bool(re.fullmatch(pattern, line)) for line in lines) == 1,
                    f"missing or repeated {suite} event {pattern}")

        if suite == "linger":
            once(arch + " kernel .+ guest .+")
            boots = set()
            events = [line for line in lines if line.startswith("PASS linger ")]
            require(len(events) == 3, "expected three systemd boots")
            for phase, event in zip(("install", "restart", "restore"), events):
                label, uid = event.rsplit(" ", 1)
                require(label == f"PASS linger {phase}", "wrong boot phase")
                boots.add(UUID(uid))
            require(len(boots) == 3, "reused systemd boot")
        elif suite == "operations":
            once("PASS installed unit commands, enrollment, renewal, restart, stopped backup and restored startup")
        elif suite in ("upgrade", "ops"):
            once(RESTORED)
            once("PASS missing, empty and swapped storage refused, returned storage started by itself")
            once("PASS restored and enrolled node kept its Pod, revision and claim")
            if suite == "ops":
                once(candidate + "  .+")
                for group in ("ops", "mounts", "interrupted", "live"):
                    once(f"== {group} exit 0")
                for case in ("first_install", "upgrade", "restore_on_a_clean_host"):
                    once(rf"test_{case}: [1-9]\d* interruption points")
            else:
                once("C8 b1783d22a8680d96895f8458f97eff3688458699")
                once("[a-f0-9]{64}  bloodkube")
                require(candidate + "  bloodkube" not in lines, "identical upgrade binaries")
                once("PASS C8 upgrade preserved WAL, Pod, revision and claim under guarded unit")
        elif suite == "pressure":
            for role in ("stock", "session"):
                once(role + " [a-f0-9]{64}  provider")
            once("retry: 3 failed syncs, 12 failed recoveries, exact rewrite and sync before duplicate")
            once("PASS sustained rotations=5 full_retries=15 commits=.+")
            once("pressure: all parts passed")
        elif suite == "enrollment":
            for program in ("bk", "loader"):
                once("[a-f0-9]{64}  " + program)
            once("OK")
            once(r"test_kill_before_every_change .+")
            once(r"SIGKILL at each step .+ ok")
            for test in ("expiry_while_running_then_renewal",
                         "expired_issuer_then_replacement", "replaced_issuer_is_no_longer_trusted"):
                once(f"test_{test} .+ ok")
        else:
            for program in ("provider", "instrumented", "init"):
                once("[a-f0-9]{64}  " + program)
            check_wal(arch, lines)
