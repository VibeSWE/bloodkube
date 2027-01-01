"""Validate the offline boot, client and network evidence against the native Q pair."""
import argparse
from pathlib import Path
import re

from boot import HERE, link, observations, require, verify_trace, verify_cold
from check_log import read_report
from pair import check_pair, validate, check_log as check_native_log


def check_boot(arch, report, native):
    artifact = native["artifact"]
    require(report["arch"] == arch and report["g1"] == "passed", "wrong target or gate")
    require(report["install_reboot"] == "passed" and "first_failure" not in report,
            "install and reboot did not pass")
    require(report.get("sandbox_and_link") == "passed", "sandbox or client test incomplete")
    require(report.get("stock_lifecycle") == "passed", "stock lifecycle incomplete")
    require(report.get("embedded_lifecycle") == "passed", "embedded lifecycle incomplete")
    require(report.get("network_attempts") == "passed", "missing network checks")
    require(report.get("kubectl") == native["stock_mtls"], "stock client version mismatch")
    require(report["accelerator"] == "kvm" and report["network"] == link.NETWORK
            and report["credentials"] == "disposable F issuer", "unexpected guest setup")
    for field in ("sha256", "loader", "needed"):
        require(report["artifact"][field] == artifact[field], f"Q candidate mismatch for {field}")
    require(re.fullmatch("[0-9a-f]{64}", report["kernel_sha256"]), "missing kernel hash")
    boots = report["boots"]
    require(len(boots) == 3, "expected installation and two independent client boots")
    for phase, entry in zip(("install", "restart", "embedded"), boots):
        require(entry["phase"] == phase and type(entry["exit"]) is int and entry["exit"] == 0,
                f"{phase} not completed")
        require(verify_trace(arch, phase, entry["events"]) == entry["boot_id"], "boot ID mismatch")
        observations.network(entry)
        require(re.fullmatch("[0-9a-f]{64}", entry["initramfs"]), "missing initramfs hash")
        require(entry["installed_sha256"] == artifact["sha256"], "wrong installed executable")
    if "cold_boots" in report:
        verify_cold(report)
    for key in ("boot_id", "initramfs"):
        require(len({entry[key] for entry in boots}) == 3, f"reused {key}")


def check_log(arch, report, lines):
    sha = report["artifact"]["sha256"]
    require(lines.count("PASS embedded command validation, cluster and worker credential rejection") == 1,
            "missing embedded client rejection checks")
    expected = [f"Q native {arch} passed {sha}"]
    for boot in report["boots"] + report.get("cold_boots", []):
        expected.extend(boot["events"])
        expected.extend(boot["attempts"])
    if "cold_boots" in report:
        expected.append("PASS cold reboot with bound Pod, identical API inventory and retained volume marker")
    expected.append(f"PASS G1 stock and embedded lifecycles {arch} {sha}")
    require(lines[-len(expected):] == expected, "VM events differ from the native run log")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=HERE / "evidence")
    parser.add_argument("--require-cold", action="store_true",
                        help="require C7 workload reboot evidence on both native architectures")
    gate = parser.add_mutually_exclusive_group()
    parser.add_argument("--single", choices=("amd64", "arm64"),
                        help="check one operational archive only, without paired acceptance")
    gate.add_argument("--require-current", action="store_true", help="require the reviewed controller and supervisor plus operational evidence")
    gate.add_argument("--require-c10", action="store_true", help="require C9 plus native operational evidence")
    gate.add_argument("--require-c9", action="store_true", help="require power and cold recovery on C9 sources")
    gate.add_argument("--require-power", action="store_true", help="require C8 power and cold recovery on C7 sources")
    args = parser.parse_args()
    operational = args.require_current or args.require_c10
    if args.single and not operational:
        parser.error("--single requires --require-current or --require-c10")
    power_required = operational or args.require_c9 or args.require_power
    paths = {arch: args.reports / (arch + ".q.json") for arch in ("arm64", "amd64")}
    if args.single:
        path = paths[args.single]
        doc = read_report(path)
        validate(args.single, doc)
        check_native_log(args.single, doc, path.with_suffix(".log").read_text())
        paths = {args.single: path}
    else:
        for arch, path in paths.items():
            if not path.is_file():
                parser.error(f"missing native {arch} evidence: {path}")
        check_pair(paths, logs=True)
    for arch, path in paths.items():
        native = read_report(path)["gates"][arch]["native"]
        report = read_report(args.reports / (arch + ".json"))
        if power_required:
            from power import C7_SOURCE, C9_SOURCE, CURRENT_SOURCE, check_candidate, check_power_log
            power = read_report(args.reports / (arch + ".power.json"))
            source = C7_SOURCE if args.require_power else C9_SOURCE
            check_candidate(power, report, native, CURRENT_SOURCE if args.require_current else source)
            check_power_log(power, (args.reports / (arch + ".power.log")).read_text().splitlines())
            log = path.with_suffix(".log").read_text().splitlines()
            for attempt in range(1, 4):
                require(f"PASS supervisor loss {attempt} stale UID rejected" in log, "missing supervisor restart")
        if args.require_cold or power_required:
            require("cold_boots" in report, f"missing C7 workload reboot for {arch}")
        if operational:
            from operations_evidence import check_operations
            check_operations(args.reports, arch, native["artifact"]["sha256"])
        check_boot(arch, report, native)
        check_log(arch, report, path.with_suffix(".log").read_text().splitlines())
        print("PASS", arch, "stock and embedded lifecycles with network tracing", report["kubectl"], native["artifact"]["sha256"])
    if args.single:
        print("PASS single target only", args.single)
    else:
        print("PASS G1 on both architectures")


if __name__ == "__main__":
    main()
