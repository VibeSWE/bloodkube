"""Check two native reports against the local frozen inputs and one another."""
import argparse
from pathlib import Path
import re

from providers import digest
from verify import PACK, frozen, read
from workload import check_native, compare, fired, plan, require


def validate(arch, report):
    def ensure(ok, description):
        if not ok:
            raise ValueError(f"{arch}: {description}")

    gate = report["gates"][arch]
    native = gate["native"]
    ensure("failure" not in report and gate["simulation"] == native["status"] == "passed",
           "missing passing fixture or candidate")
    ensure(native["suites"] == dict.fromkeys(("ae", "de", "f", "b", "c"), "passed"),
           "incomplete A–F suites")
    ensure(native["stock_mtls"] and native["runs_per_draw"] >= 2, "missing client or repeat")
    artifact = native["artifact"]
    ensure(re.fullmatch("[0-9a-f]{64}", artifact["sha256"]) and
           re.fullmatch("sha256:[0-9a-f]{64}", artifact["oci_manifest"]), "bad digest")
    for name in ("deployment.json", "service.json"):
        ensure(native["manifests"][name] == digest(PACK.parents[1]/"integration/c"/name),
               f"changed {name}")

    s4 = frozen()
    request = plan(s4["cases"][0]["seed"], read(PACK/"inputs/endpoint.json"))
    ensure(report["workload"] == request, "different workload")
    check_native(request, native["timeline"])
    endpoints = read(PACK/"golden/endpoint.json")["results"]
    compare(request["seed"], request["events"], endpoints, native["endpoint"])
    diff = native["missing_endpoint_control"]
    ensure(diff == report["missing_endpoint_control"] and diff["seed"] == 0 and
           diff["first_divergence"] == 0 and diff["observed"][0]["value"] == "",
           "missing endpoint control did not diagnose the first event")
    ensure(native["controls"]["missing_endpoint"] == native["controls"]["unfired_faults"] == "rejected",
           "negative controls missing")
    draws = read(PACK/"inputs/trace.json")
    golden = read(PACK/"golden/trace.json")["results"]
    hits = []
    for draw, expected, row in zip(draws, golden, native["replays"], strict=True):
        ensure(row["draw"] == draw, "different draw")
        compare(draw["seed"], ["WAL"], [expected], [row["result"]])
        coverage = fired(row["result"])
        ensure(row["coverage"] == coverage, "incorrect coverage")
        hits.extend(coverage)
    require(hits)
    return native


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arch in ("arm64", "amd64"):
        parser.add_argument("--"+arch, type=Path, required=True)
    args = parser.parse_args()
    arm, amd = (validate(arch, read(path)) for arch, path in vars(args).items())
    for key in ("endpoint", "replays", "manifests"):
        compare(0, [key], [arm[key]], [amd[key]])
    for key in ("sha256", "oci_manifest"):
        if arm["artifact"][key] == amd["artifact"][key]:
            raise ValueError(f"same {key} on different targets")
    print("PASS native pair: both suites, endpoint traces, S4 replays and workload manifests agree")


if __name__ == "__main__":
    main()
