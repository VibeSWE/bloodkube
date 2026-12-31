import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from check_log import check_log


BINARY = "ab" * 32
MANIFEST = "cd" * 32
LAYOUT = "01" * 32


def fixture(arch="amd64"):
    machine, kernel, client, blood = {
        "amd64": ("x86_64", "7.2.5-3-omarchy", "v1.37.1",
                  "blood 0.0.28 (#3c9f8fea, store vintage #0a10e4f8)"),
        "arm64": ("aarch64", "6.12.8-generic", "v1.35.2",
                  "blood 0.1.32 (#1234abcd, store vintage #abcdef01)"),
    }[arch]
    native = {
        "status": "passed",
        "stock_mtls": client,
        "artifact": {"sha256": BINARY, "oci_manifest": "sha256:" + MANIFEST,
                     "layout_sha256": LAYOUT},
    }
    report = {"blood": blood, "gates": {arch: {"native": native}, "other": {}},
              "extra": True}
    lines = [
        f"Client Version: {client}",
        f"Linux {kernel} {machine}",
        blood,
        f"linux/{arch} sha256:{MANIFEST} layout {LAYOUT}",
        f"{BINARY}  bloodkube",
        f"PASS native controls {arch} missing endpoint seed=0 action=0 and both unfired faults rejected",
        f"Q native {arch} passed {BINARY}",
    ]
    return report, lines


class CheckLogTests(unittest.TestCase):
    def test_staged_source_record(self):
        report, lines = fixture()
        report["gates"]["amd64"]["native"]["artifact"]["source_sha256"] = BINARY
        record = "Q staged sources " + BINARY
        check_log("amd64", report, "\n".join(lines + [record]))
        for extra in ([], [record, record], ["Q staged sources " + MANIFEST]):
            with self.assertRaisesRegex(ValueError, "source_sha256"):
                check_log("amd64", report, "\n".join(lines + extra))

    def test_success_with_chatter(self):
        for arch in ("amd64", "arm64"):
            with self.subTest(arch=arch):
                report, lines = fixture(arch)
                chatter = ["Building bloodkube", "blood build", "Kustomize Version: v5.0.0"]
                chatter.extend("+ echo " + line for line in lines)
                log = "\r\n".join(chatter + lines) + "\r\n"
                self.assertIsNone(check_log(arch, report, log))

    def test_each_record_required_anchored_and_unique(self):
        report, lines = fixture()
        for i, line in enumerate(lines):
            for replacements in ([], ["prefix " + line], [line + " suffix"], [line, line]):
                with self.subTest(record=i, replacements=replacements):
                    changed = lines[:i] + replacements + lines[i + 1:]
                    with self.assertRaises(ValueError):
                        check_log("amd64", report, "\n".join(changed))

    def test_multiple_runs(self):
        report, lines = fixture()
        for arch in ("amd64", "arm64"):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                check_log("amd64", report, "\n".join(lines + fixture(arch)[1]))

    def test_extra_conflicting_or_truncated_record(self):
        report, lines = fixture()
        for extra in (lines[4].replace(BINARY, MANIFEST), lines[4][1:],
                      lines[5].replace("amd64", "arm64"), lines[6][:-1]):
            with self.subTest(extra=extra):
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    check_log("amd64", report, "\n".join(lines + [extra]))

    def test_contradictions(self):
        report, lines = fixture()
        for i, old, new, field in [
            (0, "v1.37.1", "v1.37.2", "stock_mtls"),
            (1, "x86_64", "aarch64", "Linux"),
            (2, "0a10e4f8", "ffffffff", "blood"),
            (3, "amd64", "arm64", "oci_manifest"),
            (3, MANIFEST, BINARY, "oci_manifest"),
            (3, LAYOUT, MANIFEST, "layout_sha256"),
            (4, BINARY, LAYOUT, "sha256"),
            (5, "amd64", "arm64", "controls"),
            (5, "action=0", "action=1", "controls"),
            (6, "amd64", "arm64", "native pass"),
            (6, BINARY, MANIFEST, "native pass"),
        ]:
            with self.subTest(record=i, field=field):
                changed = lines.copy()
                changed[i] = changed[i].replace(old, new)
                with self.assertRaisesRegex(ValueError, field):
                    check_log("amd64", report, "\n".join(changed))

    def test_invalid_digests_even_when_report_agrees(self):
        for key, digest in [("sha256", BINARY), ("oci_manifest", MANIFEST),
                            ("layout_sha256", LAYOUT)]:
            for bad in (digest[:-1], digest + "0", "A" * 64, "z" * 64):
                with self.subTest(key=key, bad=bad):
                    report, lines = fixture()
                    artifact = report["gates"]["amd64"]["native"]["artifact"]
                    artifact[key] = artifact[key].replace(digest, bad)
                    with self.assertRaisesRegex(ValueError, key):
                        check_log("amd64", report, "\n".join(lines).replace(digest, bad))

    def test_malformed_report(self):
        for path, value in [
            ("blood", None), ("gates", []), ("gates.amd64", False),
            ("gates.amd64.native", "passed"), ("gates.amd64.native.status", "failed"),
            ("gates.amd64.native.stock_mtls", 37), ("gates.amd64.native.artifact", {}),
            ("gates.amd64.native.artifact.sha256", ["bad"]),
        ]:
            with self.subTest(path=path):
                report, lines = fixture()
                obj = report
                *parents, key = path.split(".")
                for parent in parents:
                    obj = obj[parent]
                obj[key] = value
                with self.assertRaisesRegex(ValueError, key):
                    check_log("amd64", report, "\n".join(lines))
        with self.assertRaisesRegex(ValueError, "report"):
            check_log("amd64", None, "")
        with self.assertRaisesRegex(ValueError, "arch"):
            check_log("x86_64", {}, "")

    def test_cli(self):
        report, lines = fixture()
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "report.json"
            log = Path(directory) / "run.log"
            log.write_text("\n".join(lines), encoding="utf-8")
            script = Path(__file__).with_name("check_log.py")
            for payload, error in [(json.dumps(report), None), ("{", "Expecting"),
                                   ('{"blood":1,"blood":2}', "duplicate"), ("{}", "blood")]:
                data.write_text(payload, encoding="utf-8")
                result = subprocess.run([sys.executable, "-B", script, "amd64", data, log],
                                        capture_output=True, text=True)
                if error is None:
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
