"""Capture C10 operational evidence without changing the candidate or live services."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SUITES = {
    "upgrade": ["integration/c/upgrade", "{binary}"],
    "operations": ["python3", "-B", "integration/c/operations.py", "{binary}"],
    "ops": ["lanes/F/ops/run.sh", "{binary}"],
    "linger": ["python3", "-B", "integration/c/linger.py", "{binary}"],
    "enrollment": ["lanes/F/enrollment/run.sh"],
    "pressure": ["sh", "lanes/A/pressure/run.sh"],
    "wal": ["bash", "lanes/A/power/run.sh"],
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def capture(out, binary, arch, suite):
    argv = SUITES[suite]
    combined = "{binary}" in argv
    prefix = out / f"{arch}.{suite}"
    path = Path(f"{prefix}.log")
    report = Path(f"{prefix}.json")
    if report.exists():
        raise SystemExit(f"report exists: {report}")
    candidate = digest(binary) if combined else None
    print(f"starting {arch} {suite}", flush=True)
    with path.open("xb") as stream:
        try:
            subprocess.run([str(binary) if a == "{binary}" else a for a in argv],
                           cwd=ROOT, check=True, stdout=stream, stderr=subprocess.STDOUT)
        except subprocess.CalledProcessError:
            print(path.read_text(errors="replace")[-1800:], file=sys.stderr)
            raise
    if combined and digest(binary) != candidate:
        raise SystemExit("candidate changed during test")
    record = dict(arch=arch, suite=suite, candidate=candidate, log_sha256=digest(path),
                  host=platform.release(), exit=0)
    with report.open("x") as stream:
        json.dump(record, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(f"passed {arch} {suite}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("binary", type=Path, nargs="?", help="required for combined-node suites")
    parser.add_argument("--suite", choices=SUITES, action="append")
    args = parser.parse_args()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if not arch or platform.system() != "Linux" or not __debug__ or not os.geteuid():
        parser.error("ordinary native Linux amd64 or arm64 user with Python assertions required")
    os.environ.update(BLOOD_OFFLINE="1", BLOOD_NO_VERDICT_CACHE="1", PYTHONOPTIMIZE="0",
                      PYTHONDONTWRITEBYTECODE="1")
    if any("{binary}" in SUITES[s] for s in args.suite or SUITES) and not args.binary:
        parser.error("supply a candidate for combined-node tests")
    binary = args.binary.resolve(strict=True) if args.binary else None
    args.out.mkdir(parents=True, exist_ok=True)
    if not args.suite:
        q = json.loads((args.out / f"{arch}.q.json").read_text())
        expected = q["gates"][arch]["native"]["artifact"]["sha256"]
        if digest(args.binary) != expected:
            parser.error("rebuild differs from Q candidate")
    for suite in args.suite or SUITES:
        capture(args.out, binary, arch, suite)


if __name__ == "__main__":
    main()
