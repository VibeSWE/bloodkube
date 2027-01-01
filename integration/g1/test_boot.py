"""Offline regressions for the three guest traces."""
from copy import deepcopy
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from boot import HERE, link
from check import check_boot, check_log, read_report


class BootEvidence(unittest.TestCase):
    def setUp(self):
        self.report = read_report(HERE / "evidence/arm64.json")
        q = read_report(HERE / "evidence/arm64.q.json")
        self.native = q["gates"]["arm64"]["native"]

    def reject(self, report):
        with self.assertRaises(ValueError):
            check_boot("arm64", report, self.native)

    def test_archives(self):
        for arch in ("arm64", "amd64"):
            q = read_report(HERE / f"evidence/{arch}.q.json")
            check_boot(arch, read_report(HERE / f"evidence/{arch}.json"),
                       q["gates"][arch]["native"])

    def test_each_observation_required(self):
        for i, boot in enumerate(self.report["boots"]):
            for j, event in enumerate(boot["events"]):
                with self.subTest(event=event):
                    report = deepcopy(self.report)
                    del report["boots"][i]["events"][j]
                    self.reject(report)

    def test_replayed_boot(self):
        a, b, _ = self.report["boots"]
        b["boot_id"] = a["boot_id"]
        b["events"][0] = "boot restart " + a["boot_id"]
        self.reject(self.report)

    def test_tampered_observations(self):
        events = self.report["boots"][1]["events"]
        for i, value in [(1, "interfaces lo eth0"), (2, "recovered v0 red n2 combined linux/arm64 0.0.28"),
                         (4, "interfaces lo eth0 eth1"), (5, events[5].replace("samples=3", "samples=0")),
                         (6, "processes 2 3 3"), (7, "loopback 0.0.0.0:443"), (7, "loopback 127.0.0.1:0"),
                         (10, "client connected"), (12, events[12].removesuffix(" cleaned")),
                         (16, "test-link 0.0.0.0:6443"), (17, "client mTLS optional"),
                         (-2, "client connected")]:
            with self.subTest(event=value):
                report = deepcopy(self.report)
                report["boots"][1]["events"][i] = value
                self.reject(report)

    def test_lifecycle_continuity(self):
        cases = [
            ("stock guard", "Ready", "Pending"),
            ("peer ", "uid=u6", "uid=u7"),
            ("after-api ", "pid=", "pid=9"),
            ("after-worker ", "net=", "net=9"),
            ("stock watched", "marker=u6", "marker=u14"),
            ("replacement ", "marker=", "marker=9"),
            ("sandboxes reaped", "marker=", "marker=9"),
        ]
        for prefix, old, new in cases:
            with self.subTest(prefix=prefix):
                report = deepcopy(self.report)
                events = report["boots"][1]["events"]
                i = next(i for i, line in enumerate(events) if line.startswith(prefix))
                events[i] = events[i].replace(old, new)
                self.reject(report)

    def test_reused_sandbox(self):
        events = self.report["boots"][1]["events"]
        old = next(line for line in events if line.startswith("running "))
        i = next(i for i, line in enumerate(events) if line.startswith("replacement "))
        events[i] = old.replace("running", "replacement")
        self.reject(self.report)

    def test_sandbox_identity(self):
        events = self.report["boots"][1]["events"]
        pid = events[5].split()[2]
        events[5] = events[5].replace(pid, "pid=" + events[6].split()[2])
        self.reject(self.report)

    def test_client_setup(self):
        for key, value in [("network", "bridged"), ("kubectl", "v0"), ("sandbox_and_link", "pending"),
                           ("stock_lifecycle", "pending"), ("embedded_lifecycle", "pending"),
                           ("network_attempts", "failed")]:
            with self.subTest(field=key):
                report = deepcopy(self.report)
                report[key] = value
                self.reject(report)

    def test_conflicting_results(self):
        for key, value in [("installed_sha256", "0" * 64), ("exit", False), ("exit", "timeout"),
                           ("initramfs", self.report["boots"][0]["initramfs"])]:
            with self.subTest(field=key):
                report = deepcopy(self.report)
                report["boots"][1][key] = value
                self.reject(report)
        self.report["g1"] = "pending"
        self.reject(self.report)

    def test_unexpected_network_destinations(self):
        for phase in range(3):
            for attempt in ("NET 77 connect 203.0.113.1 443", "NET 88 sendto 192.0.2.53 53",
                            "NET 45 sendmmsg 2001:db8::1 443", "NET 80 connect 10.0.0.1 9000"):
                with self.subTest(phase=phase, attempt=attempt):
                    report = deepcopy(self.report)
                    rows = report["boots"][phase]["attempts"]
                    rows.insert(-1, attempt)
                    rows[-1] = f"NET end {len(rows)-1}"
                    self.reject(report)

    def test_incomplete_trace(self):
        for i in range(3):
            with self.subTest(boot=i):
                report = deepcopy(self.report)
                report["boots"][i]["attempts"].pop()
                self.reject(report)
        for part in ("NET 1 sendto", "connect 10.0.0.254", "connect 127.0.0.1", "sendto 10.0.0.2"):
            with self.subTest(part=part):
                report = deepcopy(self.report)
                rows = report["boots"][2]["attempts"]
                rows.remove(next(row for row in rows if part in row))
                rows[-1] = f"NET end {len(rows)-1}"
                self.reject(report)

    def test_embedded_transcript(self):
        for pattern, replacement in (("get configmaps", "get pods"), ("marker=u6", "marker=u9"),
                                     ('"type":"ADDED"', '"type":"DELETED"'), ("OUT A", "OUT B"),
                                     ("CLI ", "CLI 9"), ("config=guest-config", "config=wrong")):
            with self.subTest(pattern=pattern):
                report = deepcopy(self.report)
                lines = report["boots"][2]["transcript"]
                index = next(i for i, line in enumerate(lines) if pattern in line)
                lines[index] = lines[index].replace(pattern, replacement)
                self.reject(report)

    def test_no_false_certificate_rejection(self):
        for error in ("error: EOF", "connection refused", "x509: unknown authority", ""):
            with self.subTest(error=error), patch.object(link.sp, "run") as run:
                run.return_value = CompletedProcess([], int(bool(error)), "", error)
                with self.assertRaisesRegex(RuntimeError, "expected client certificate"):
                    link.client(HERE, link.LINK)
                run.assert_called_once()

    def test_isolated_client_credentials(self):
        with patch.object(link.sp, "run") as run:
            run.side_effect = [
                CompletedProcess([], 1, "", "remote error: tls: certificate required"),
                CompletedProcess([], 0, '{"kind":"List","items":[]}'),
                CompletedProcess([], 0, '{"kind":"PodList","items":[],"metadata":{"resourceVersion":"0"}}'),
            ]
            link.client(HERE, link.LINK)
        self.assertEqual(len(run.call_args_list), 3)
        for i, call in enumerate(run.call_args_list):
            cmd = call.args[0]
            self.assertEqual(set(call.kwargs["env"]), {"HOME", "PATH", "GOMAXPROCS"})
            self.assertEqual(call.kwargs["env"]["GOMAXPROCS"], "2")
            self.assertEqual(call.kwargs["env"]["HOME"], str(HERE))
            self.assertIn("--kubeconfig=/dev/null", cmd)
            self.assertIn("--tls-server-name=red.bk.test", cmd)
            self.assertIn(f"--certificate-authority={HERE}/ca.pem", cmd)
            self.assertEqual(f"--client-certificate={HERE}/admin.pem" in cmd, i > 0)
            self.assertEqual(f"--client-key={HERE}/admin.key" in cmd, i > 0)

    def test_stale_log(self):
        lines = (HERE / "evidence/arm64.q.log").read_text().splitlines()
        check_log("arm64", self.report, lines)
        with self.assertRaisesRegex(ValueError, "client rejection"):
            check_log("arm64", self.report, [s for s in lines if not s.startswith("PASS embedded command")])
        with self.assertRaisesRegex(ValueError, "VM events"):
            check_log("arm64", self.report, lines[:-1])

    def test_wrong_candidate(self):
        self.native["artifact"]["sha256"] = "0" * 64
        self.reject(self.report)
