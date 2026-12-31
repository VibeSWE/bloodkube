"""Check consistency of a native Q report and log, without authenticating
either input or verifying runtime behavior.
"""

import argparse
import json
import re
from pathlib import Path


_MACHINES = {"amd64": "x86_64", "arm64": "aarch64"}
_DIGEST = r"[0-9a-f]{64}"
_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[\w.-]+)?(?:\+[\w.-]+)?"
_CONTROLS = "missing endpoint seed=0 action=0 and both unfired faults rejected"

# Identify candidate records separately from checking their values so a
# second, malformed record cannot silently disappear beside a valid one.
_RECORDS = {
    "stock_mtls": re.compile(r"Client Version:.*"),
    "Linux": re.compile(r"Linux [0-9]\S* .*"),
    "blood": re.compile(r"blood [0-9].*"),
    "oci_manifest/layout_sha256": re.compile(r"linux/\S+ (?:sha256:.*|.* layout .*)"),
    "sha256": re.compile(r"(?:[0-9A-Fa-f]{8,}|\S{64})\s+bloodkube"),
    "source_sha256": re.compile(r"Q staged sources\b.*"),
    "controls": re.compile(r"PASS native controls\b.*"),
    "native pass": re.compile(r"Q native \S+ passed\b.*"),
}


def _object(value, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected an object")
    return value


def _field(obj, key, path, pattern):
    value = obj.get(key)
    if not isinstance(value, str) or not re.fullmatch(pattern, value, re.ASCII):
        raise ValueError(f"{path}.{key}: missing or invalid value")
    return value


def check_log(arch: str, report: dict, log: str) -> None:
    """Raise ValueError unless exactly one set of log records matches report."""
    if not isinstance(arch, str) or arch not in _MACHINES:
        raise ValueError("arch: expected amd64 or arm64")
    if not isinstance(log, str):
        raise ValueError("log: expected text")
    _object(report, "report")
    blood = _field(report, "blood", "report",
                   rf"blood {_VERSION} \(#[0-9a-f]{{8}}, store vintage #[0-9a-f]{{8}}\)")
    gates = _object(report.get("gates"), "gates")
    target = _object(gates.get(arch), f"gates.{arch}")
    path = f"gates.{arch}.native"
    native = _object(target.get("native"), path)
    if native.get("status") != "passed":
        raise ValueError(f"{path}.status: expected 'passed'")
    client = _field(native, "stock_mtls", path, "v" + _VERSION)
    path += ".artifact"
    artifact = _object(native.get("artifact"), path)
    binary = _field(artifact, "sha256", path, _DIGEST)
    manifest = _field(artifact, "oci_manifest", path, "sha256:" + _DIGEST)
    layout = _field(artifact, "layout_sha256", path, _DIGEST)

    expected = {
        "stock_mtls": f"Client Version: {client}",
        "blood": blood,
        "oci_manifest/layout_sha256": f"linux/{arch} {manifest} layout {layout}",
        "sha256": f"{binary}  bloodkube",
        "controls": f"PASS native controls {arch} {_CONTROLS}",
        "native pass": f"Q native {arch} passed {binary}",
    }
    if "source_sha256" in artifact:
        sources = _field(artifact, "source_sha256", path, _DIGEST)
        expected["source_sha256"] = f"Q staged sources {sources}"
    seen = {}
    for number, line in enumerate(log.splitlines(), 1):
        for name, pattern in _RECORDS.items():
            if not pattern.fullmatch(line):
                continue
            if name in seen:
                raise ValueError(f"{name}: ambiguous log lines {seen[name]} and {number}")
            seen[name] = number
            if name == "Linux":
                matches = re.fullmatch(rf"Linux [0-9]\S* {_MACHINES[arch]}", line)
            else:
                matches = line == expected.get(name)
            if not matches:
                raise ValueError(f"{name}: log line {number} is malformed or disagrees with report for {arch}")
            break
    for name in (*expected, "Linux"):
        if name not in seen:
            raise ValueError(f"{name}: missing log record")


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _invalid_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def read_report(path):
    return json.loads(path.read_text(encoding="utf-8"),
                      object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arch", choices=_MACHINES)
    parser.add_argument("report", type=Path)
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    try:
        report = read_report(args.report)
        check_log(args.arch, report, args.log.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
