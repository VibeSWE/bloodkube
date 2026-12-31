"""Host-side negative controls. The stock wire case uses a loopback fixture only."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import shutil
import threading
import unittest
from unittest.mock import patch

from providers import audit, guest, stock
from reference import conditional_update
from verify import PACK, read
from workload import NATIVE, check, check_native, compare, plan, require, simulate


class Gate(unittest.TestCase):
    def setUp(self):
        self.request = plan(42, read(PACK / "inputs/endpoint.json"))
        self.rows = read(PACK / "golden/endpoint.json")["results"]

    def test_first_difference(self):
        for actual, index in [([], 0), (self.rows[:-1], 4), (self.rows + [{}], 5)]:
            with self.assertRaises(ValueError) as caught:
                compare(42, self.request["events"], self.rows, actual)
            self.assertEqual(caught.exception.args[0]["first_divergence"], index)
            self.assertEqual(caught.exception.args[0]["seed"], 42)

    def test_guest_dependencies_and_identity(self):
        for action, key, bad in [
                ("baseline", "images", ["preload"]), ("baseline", "external_network", True),
                ("reboot", "node", "other"), ("ready", "node", "foreign"),
                ("restart-worker", "container", "s2"), ("replace", "pod", "u1"),
                ("replace", "marker", "lost"), ("inventory", "resources", ["leak"]),
                ("inventory", "downloads", ["image"]), ("inventory", "helpers", ["cri"]),
                ("inventory", "synthetic_node", True), ("inventory", "injected_dns", True),
                ("inventory", "external_attempts", ["dns"])]:
            with self.subTest(action=action, key=key):
                trace = json.loads(json.dumps(simulate(self.request, self.rows)))
                i = self.request["actions"].index(action)
                trace["timeline"][i]["value"][key] = bad
                with self.assertRaises(ValueError) as caught:
                    check(self.request, self.rows, trace)
                self.assertEqual(caught.exception.args[0]["first_divergence"], i)

    @patch("providers.shutil.which", return_value="fixture-qemu")
    @patch("providers.audit", return_value={"sha256": "fixture"})
    def test_guest_transport_fixture(self, _audit, _which):
        data = PACK / "inputs/endpoint.json"

        def serial(args, cwd, **kwargs):
            self.assertEqual(args[args.index("-nic") + 1], "none")
            self.assertEqual((cwd / "blank").stat().st_size, 4 << 30)
            request = read(cwd / "plan")
            self.assertEqual(request["plan"], self.request)
            report = simulate(self.request, self.rows)
            report["request"] = request
            return b"boot\nQ_REPORT " + json.dumps(report).encode() + b"\n"

        for arch in ("amd64", "arm64"):
            with patch("providers.subprocess.check_output", side_effect=serial):
                evidence = guest(arch, data, data, data, self.request)
                check(self.request, self.rows, evidence["report"])
            with patch("providers.subprocess.check_output", return_value=b"boot only"):
                with self.assertRaisesRegex(ValueError, "Q_REPORT"):
                    guest(arch, data, data, data, self.request)

    def test_empty_and_partial_sweeps(self):
        for hits in ([], ["torn-tail"], ["lost-reply"]):
            with self.assertRaisesRegex(ValueError, "unfired"):
                require(hits)

    def test_native_timeline(self):
        running = dict(pod="u3", node="n1", container="pid/net")
        values = dict(install=dict(cluster="red", node="n1"), ready=running,
                      endpoint=["10.0.0.1"], withdraw=[], write="u3",
                      replace=dict(pod="u16", marker="u3"))
        values.update({"restart-api": running, "restart-worker": running,
                       "replacement-endpoint": ["10.0.0.1"]})
        timeline = [dict(action=a, value=values.get(a, True)) for a in NATIVE]
        check_native(self.request, timeline)
        for action, bad in [("endpoint", []), ("withdraw", ["10.0.0.1"]),
                            ("logs", False), ("restart-api", dict(running, container="other")),
                            ("replace", dict(pod="u16", marker="u16")), ("delete", False)]:
            changed = timeline.copy()
            changed[NATIVE.index(action)] = dict(action=action, value=bad)
            with self.assertRaises(ValueError) as caught:
                check_native(self.request, changed)
            self.assertEqual(caught.exception.args[0]["first_divergence"], NATIVE.index(action))

    def test_loader_is_specific_to_architecture(self):
        elf = ("ELF64\nMachine: AArch64\n[Requesting program interpreter: "
               "/lib/ld-linux-aarch64.so.1]\nShared library: [ld-linux-aarch64.so.1]")
        with patch("providers.subprocess.check_output", return_value=elf):
            audit(PACK/"SHA256SUMS", "arm64")
        with patch("providers.subprocess.check_output", return_value=elf.replace("ld-linux-aarch64", "ld-linux-x86-64")):
            with self.assertRaisesRegex(ValueError, "dependency"):
                audit(PACK/"SHA256SUMS", "arm64")

    def test_hidden_link(self):
        for extra in ["Shared library: [libexternal.so]", "(RUNPATH) /tmp"]:
            with patch("providers.subprocess.check_output", return_value="ELF64\nMachine: AArch64\n" + extra):
                with self.assertRaisesRegex(ValueError, "dependency"):
                    audit(None, "arm64")

    @unittest.skipUnless(shutil.which("kubectl"), "stock client missing")
    def test_configmap_reference(self):
        conditional_update()

    @unittest.skipUnless(shutil.which("kubectl"), "stock client missing")
    def test_stock_loopback_fixture(self):
        class Fixture(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.partition("?")[0] != "/apis/discovery.k8s.io/v1/namespaces/ns/endpointslices":
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                item = dict(metadata=dict(labels={"kubernetes.io/service-name": "svc"}),
                            endpoints=[dict(conditions=dict(ready=True), addresses=["10.0.0.1"]),
                                       dict(conditions=dict(ready=False), addresses=["10.0.0.2"])])
                self.wfile.write(json.dumps(dict(kind="EndpointSliceList", items=[item])).encode())

        with HTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                self.assertEqual(stock(server.server_port), ["10.0.0.1"])
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
