"""Validate the offline boot, sandbox and stock client evidence against the native Q pair."""
import argparse
from pathlib import Path
import re

from boot import HERE, link, require, verify_trace
from check_log import read_report
from pair import check_pair


def check_boot(arch, report, native):
    artifact = native["artifact"]
    require(report["arch"] == arch and report["g1"] == "pending", "wrong target or gate")
    require(report["install_reboot"] == "passed" and "first_failure" not in report,
            "install and reboot did not pass")
    require(report.get("sandbox_and_link") == "passed", "sandbox or client test incomplete")
    require(report.get("stock_lifecycle") == "passed", "stock lifecycle incomplete")
    require(report.get("kubectl") == native["stock_mtls"], "stock client version mismatch")
    require(report["accelerator"] == "kvm" and report["network"] == link.NETWORK
            and report["credentials"] == "disposable F issuer", "unexpected guest setup")
    for field in ("sha256", "loader", "needed"):
        require(report["artifact"][field] == artifact[field], f"Q candidate mismatch for {field}")
    require(re.fullmatch("[0-9a-f]{64}", report["kernel_sha256"]), "missing kernel hash")
    first, second = report["boots"]
    for phase, entry in (("install", first), ("restart", second)):
        require(entry["phase"] == phase and type(entry["exit"]) is int and entry["exit"] == 0,
                f"{phase} not completed")
        require(verify_trace(arch, phase, entry["events"]) == entry["boot_id"], "boot ID mismatch")
        require(re.fullmatch("[0-9a-f]{64}", entry["initramfs"]), "missing initramfs hash")
        require(entry["installed_sha256"] == artifact["sha256"], "wrong installed executable")
    require(first["boot_id"] != second["boot_id"], "same boot ID after restart")
    require(first["initramfs"] != second["initramfs"], "reused installer image")


def check_log(arch, report, lines):
    sha = report["artifact"]["sha256"]
    expected = [f"Q native {arch} passed {sha}"]
    for boot in report["boots"]:
        expected.extend(boot["events"])
    expected.append(f"PASS stock kubectl lifecycle {arch} {sha}")
    require(lines[-len(expected):] == expected, "VM events differ from the native run log")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=HERE / "evidence")
    args = parser.parse_args()
    paths = {arch: args.reports / (arch + ".q.json") for arch in ("arm64", "amd64")}
    check_pair(paths, logs=True)
    for arch, path in paths.items():
        native = read_report(path)["gates"][arch]["native"]
        report = read_report(args.reports / (arch + ".json"))
        check_boot(arch, report, native)
        check_log(arch, report, path.with_suffix(".log").read_text().splitlines())
        print("PASS", arch, "stock kubectl lifecycle", report["kubectl"], native["artifact"]["sha256"])
    print("G1 pending")


if __name__ == "__main__":
    main()
