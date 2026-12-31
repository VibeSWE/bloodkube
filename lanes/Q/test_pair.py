"""Recheck paired native reports offline, including contradictory evidence."""
from copy import deepcopy
from pathlib import Path
import json
import tempfile
import unittest

from pair import check_pair, validate
from verify import read

EVIDENCE = Path(__file__).resolve().parents[2] / "integration/q/evidence"


class NativeReports(unittest.TestCase):
    def test_archives(self):
        for folder in (EVIDENCE, EVIDENCE.with_name("reconciliation")):
            with self.subTest(folder=folder.name):
                check_pair({arch: folder / f"{arch}.json" for arch in ("arm64", "amd64")}, logs=True)

    def test_wrong_archive_generation(self):
        for arch in ("arm64", "amd64"):
            paths = {name: EVIDENCE / f"{name}.json" for name in ("arm64", "amd64")}
            paths[arch] = EVIDENCE.with_name("reconciliation") / f"{arch}.json"
            with self.subTest(replaced=arch), self.assertRaisesRegex(ValueError, "different staged sources"):
                check_pair(paths, logs=True)

    def test_mixed_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for arch in ("arm64", "amd64"):
                report = read(EVIDENCE / f"{arch}.json")
                artifact = report["gates"][arch]["native"]["artifact"]
                artifact["sha256"] = ("1" if arch == "arm64" else "2") * 64
                with self.assertRaisesRegex(ValueError, "missing staged source"):
                    validate(arch, report)
                artifact["source_sha256"] = artifact["sha256"]
                path = paths[arch] = Path(tmp) / f"{arch}.json"
                path.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "different staged sources"):
                check_pair(paths)
            paths["amd64"] = EVIDENCE / "amd64.json"
            with self.assertRaisesRegex(ValueError, "different staged sources"):
                check_pair(paths)

    def test_contradictions(self):
        base = read(EVIDENCE / "amd64.json")
        for key, value in (
            ("version", 1),
            ("host", "Linux-6.1-aarch64-with-glibc2.41"),
            ("workload.seed", False),
            ("fixture.endpoint.0.value", ""),
            ("replays.0.coverage", []),
            ("gates.amd64.file_replays_per_draw", 1),
            ("gates.amd64.native.seed", 3),
            ("gates.amd64.native.stock_mtls", "pending"),
            ("gates.amd64.native.runs_per_draw", 2.5),
            ("gates.amd64.native.artifact.layout_sha256", "incomplete"),
            ("gates.amd64.native.artifact.loader", ["/lib/ld-linux-aarch64.so.1"]),
            ("gates.amd64.native.artifact.needed", ["libx.so"]),
            ("gates.amd64.native.controls.missing_coverage", "other failure"),
            ("gates.amd64.native.replays.0.draw.seed", False),
        ):
            with self.subTest(field=key):
                report = deepcopy(base)
                node = report
                *parts, name = key.split(".")
                for part in parts:
                    node = node[int(part) if part.isdigit() else part]
                node[name] = value
                with self.assertRaises(ValueError):
                    validate("amd64", report)

    def test_matching_but_incorrect_control(self):
        report = read(EVIDENCE / "arm64.json")
        report["missing_endpoint_control"]["expected"] = []
        report["gates"]["arm64"]["native"]["missing_endpoint_control"] = report["missing_endpoint_control"]
        with self.assertRaises(ValueError):
            validate("arm64", report)


if __name__ == "__main__":
    unittest.main()
