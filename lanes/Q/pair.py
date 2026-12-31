"""Check two native reports against the local frozen inputs and one another."""
import argparse
from pathlib import Path
import re

from check_log import check_log, read_report
from providers import MACHINES, check_dependencies, digest
from verify import PACK, frozen, read
from workload import check, check_native, compare, fired, plan, require


def validate(arch, report):
    def ensure(ok, description):
        if not ok:
            raise ValueError(f"{arch}: {description}")

    compare(0, ["version"], [0], [report["version"]])
    host = report["host"]
    ensure(re.fullmatch(rf"Linux-.+-{MACHINES[arch][0]}(?:-with-.+)?", host),
           "host does not match native target")
    gate = report["gates"][arch]
    native = gate["native"]
    ensure("failure" not in report and gate["simulation"] == native["status"] == "passed",
           "missing passing fixture or candidate")
    ensure(native["suites"] == dict.fromkeys(("ae", "de", "f", "b", "c"), "passed"),
           "incomplete A–F suites")
    ensure(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:[-+][\w.+-]+)?", native["stock_mtls"]),
           "missing stock client version")
    for count in (gate["file_replays_per_draw"], native["runs_per_draw"]):
        ensure(type(count) is int and count >= 2, "missing repeat")
    artifact = native["artifact"]
    check_dependencies(arch, artifact["loader"], artifact["needed"])
    if "source_sha256" in artifact:
        ensure(re.fullmatch("[0-9a-f]{64}", artifact["source_sha256"]), "bad staged source digest")
    else:
        # The two archived 35ec5e3 binaries predate staged source hashes.
        legacy = {"arm64": "e40dac0dce1df941bb99b9bff01d99c4305813d827d0a8bf183b6811b0224263",
                  "amd64": "6e246fa1cfc2c00b2ef6489e6bc6180cb6956a6f453b16f9589a9c3d96f9844b"}
        ensure(artifact["sha256"] == legacy[arch], "missing staged source digest")
    ensure(re.fullmatch("[0-9a-f]{64}", artifact["sha256"]) and
           re.fullmatch("[0-9a-f]{64}", artifact["layout_sha256"]) and
           re.fullmatch("sha256:[0-9a-f]{64}", artifact["oci_manifest"]), "bad digest")
    for name in ("deployment.json", "service.json"):
        ensure(native["manifests"][name] == digest(PACK.parents[1]/"integration/c"/name),
               f"changed {name}")

    s4 = frozen()
    request = plan(s4["cases"][0]["seed"], read(PACK/"inputs/endpoint.json"))
    seed = request["seed"]
    compare(seed, ["workload", "seed"], [request, seed], [report["workload"], native["seed"]])
    check_native(request, native["timeline"])
    endpoints = read(PACK/"golden/endpoint.json")["results"]
    check(request, endpoints, report["fixture"])
    compare(request["seed"], request["events"], endpoints, native["endpoint"])
    # Both reports must describe the expected first failure, even if they agree.
    omitted = [dict(endpoints[0], value="")]
    diff = dict(seed=seed, first_divergence=0, action=request["events"][:1],
                expected=endpoints[:1], observed=omitted, trace=omitted)
    for source in (report, native):
        compare(seed, ["missing endpoint"], [diff], [source["missing_endpoint_control"]])
    ensure(native["controls"]["missing_endpoint"] == native["controls"]["unfired_faults"] == "rejected",
           "negative controls missing")
    ensure(native["controls"]["missing_coverage"] == "unfired required faults: lost-reply, torn-tail",
           "incorrect silent sweep diagnostic")
    draws = read(PACK/"inputs/trace.json")
    golden = read(PACK/"golden/trace.json")["results"]
    hits = []
    for draw, expected, row in zip(draws, golden, native["replays"], strict=True):
        compare(draw["seed"], ["draw"], [draw], [row["draw"]])
        compare(draw["seed"], ["WAL"], [expected], [row["result"]])
        coverage = fired(row["result"])
        ensure(row["coverage"] == coverage, "incorrect coverage")
        hits.extend(coverage)
    require(hits)
    compare(seed, draws, native["replays"], report["replays"])
    return native


def check_pair(paths, logs=False):
    results = {}
    for arch, path in paths.items():
        report = read_report(path)
        results[arch] = validate(arch, report)
        if logs:
            check_log(arch, report, path.with_suffix(".log").read_text(encoding="utf-8"))
    arm, amd = results["arm64"], results["amd64"]
    if arm["artifact"].get("source_sha256") != amd["artifact"].get("source_sha256"):
        raise ValueError("different staged sources across targets")
    for key in ("endpoint", "replays", "manifests"):
        compare(0, [key], [arm[key]], [amd[key]])
    for key in ("sha256", "oci_manifest", "layout_sha256"):
        if arm["artifact"][key] == amd["artifact"][key]:
            raise ValueError(f"same {key} on different targets")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arch in ("arm64", "amd64"):
        parser.add_argument("--"+arch, type=Path, required=True)
    parser.add_argument("--logs", action="store_true",
                        help="also require a matching .log beside each JSON report")
    args = parser.parse_args()
    try:
        check_pair({"arm64": args.arm64, "amd64": args.amd64}, args.logs)
    except (ValueError, OSError, LookupError, AttributeError, TypeError, RecursionError) as exc:
        parser.error(f"invalid native evidence: {exc}")
    print("PASS native pair: both suites, endpoint traces, S4 replays and workload manifests agree")


if __name__ == "__main__":
    main()
