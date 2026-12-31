"""Offline Q gate driver. Errors include the first unequal observation."""
import argparse
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from providers import MACHINES, audit, digest, disk_replay, guest, stock
from workload import check, compare, fired, plan, require, simulate

HERE = Path(__file__).resolve().parent
PACK = HERE.parents[1] / "investigations/s3"


def read(path):
    return json.loads(path.read_bytes())


def model(mode, inputs):
    return json.loads(subprocess.check_output(
        [sys.argv[1], mode], input=json.dumps(inputs), text=True, timeout=10))


def frozen():
    for line in (PACK / "SHA256SUMS").read_text().splitlines():
        sha, name = line.split()
        if digest(PACK / name) != sha:
            raise ValueError("changed v0 fixture " + name)
    source = PACK.parent / "s4/traces.json"
    if source.read_bytes() != (PACK / "s4.json").read_bytes():
        raise ValueError("S4 mapping changed")
    return read(source)


def sweep(s4, reference, suppress):
    draws = read(PACK / "inputs/trace.json")
    runs = []
    hits = []
    for draw, case, expected in zip(draws, s4["cases"], reference, strict=True):
        seed = draw["seed"]
        compare(seed, ["draw"], [dict(seed=case["seed"], cut=case["decisions"][0],
                                     power=case["decisions"][1])], [draw])
        compare(seed, s4["actions"], case["observations"], expected["observations"])
        compare(seed, ["S4"], [[case["token"], case["recovered_mask"], s4["final_wal"]]],
                [[expected["token"], expected["recovered_mask"], expected["final_wal"]]])
        mode = "control" if suppress else "inject"
        row = model(mode, draw)
        for _ in range(2):
            replay = model(mode, draw)
            compare(seed, row["observations"], row["observations"], replay["observations"])
            compare(seed, ["replay"], [row], [replay])
        if not suppress:
            compare(seed, case["observations"], case["observations"], row["observations"])
            compare(seed, ["v0"], [expected], [row])
            for _ in range(2):
                disk = disk_replay(draw)
                compare(seed, case["observations"], case["observations"], disk["observations"])
                compare(seed, ["disk"], [expected], [disk])
        control = model("control", draw)
        if fired(control) or control["retry"] != "none" or (draw["cut"] == 0 and fired(row)):
            raise ValueError(dict(seed=seed, unexpected_fault=control))
        hits.extend(fired(row))
        runs.append(dict(draw=draw, coverage=fired(row), result=row))
    try:
        require(hits)
    except ValueError as error:
        raise ValueError(dict(reason=str(error), trace=runs)) from error
    return runs


def proof():
    local = Path.home() / ".elan/toolchains/leanprover--lean4---v4.37.1/bin/lean"
    lean = str(local) if local.is_file() else shutil.which("lean")
    result = dict(spec="pending", blean="pending", exporter=shutil.which("blood-blean"))
    # Avoid invoking an Elan proxy which could attempt a toolchain download.
    if lean and Path(lean).resolve().name != "elan" and Path(lean).parent != Path.home() / ".elan/bin":
        subprocess.run([lean, HERE / "Commit.lean"], check=True, timeout=60)
        result.update(spec="passed", version=subprocess.check_output(
            [lean, "--version"], text=True).strip())
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("model", type=Path)
    p.add_argument("--report", type=Path)
    controls = p.add_mutually_exclusive_group()
    controls.add_argument("--omit-endpoint", action="store_true")
    controls.add_argument("--suppress-faults", action="store_true")
    p.add_argument("--native", type=Path, help="A–F binary built and staged by integration/run")
    p.add_argument("--guest", choices=MACHINES)
    p.add_argument("--kernel", type=Path)
    p.add_argument("--initrd", type=Path)
    p.add_argument("--candidate", type=Path)
    p.add_argument("--stock-port", type=int)
    p.add_argument("--ca", type=Path)
    p.add_argument("--expect-ip")
    opts = p.parse_args()
    if any([opts.guest, opts.kernel, opts.initrd, opts.candidate]) and not all(
            [opts.guest, opts.kernel, opts.initrd, opts.candidate]):
        p.error("guest requires --guest ARCH --kernel FILE --initrd FILE --candidate FILE")
    if any([opts.stock_port is not None, opts.ca, opts.expect_ip]) and not all(
            [opts.stock_port, opts.ca, opts.expect_ip]):
        p.error("stock requires --stock-port PORT --ca FILE --expect-ip IP")

    gates = {arch: dict(guest="pending", simulation="pending", g1="pending", native=dict(status="pending"),
                        qemu=shutil.which("qemu-system-" + machine[0]))
             for arch, machine in MACHINES.items()}
    result = dict(version=0, gates=gates, stock="pending", host=platform.platform(),
                  kubectl=shutil.which("kubectl"), reference="Kubernetes 1.37.3 (fixture only)",
                  blood=subprocess.check_output(["blood", "--version"], text=True).strip())
    try:
        s4 = frozen()
        trace = read(PACK / "golden/trace.json")
        endpoint = read(PACK / "golden/endpoint.json")
        if trace["version"] != 0 or endpoint["version"] != 0:
            raise ValueError("requires v0")
        for image in trace["workload"]:
            gates[image["target"].split("/")[1]]["empty_layer_fixture"] = image["digest"]
        arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
        gates[arch]["simulation"] = "failed"
        gates[arch]["fixture_binary"] = audit(opts.model, arch)
        events = read(PACK / "inputs/endpoint.json")
        request = plan(s4["cases"][0]["seed"], events)
        result["workload"] = request
        rows = endpoint["results"]
        simulation = simulate(request, model("omit" if opts.omit_endpoint and not opts.native else "endpoint", events))
        check(request, rows, simulation)
        result["fixture"] = simulation
        try:
            check(request, rows, simulate(request, model("omit", events)))
        except ValueError as error:
            result["missing_endpoint_control"] = error.args[0]
        else:
            raise RuntimeError("missing endpoint escaped")
        result["replays"] = sweep(s4, trace["results"], opts.suppress_faults and not opts.native)
        gates[arch]["file_replays_per_draw"] = 2
        gates[arch]["simulation"] = "passed"
        result["proof"] = dict(spec="failed", blean="pending")
        result["proof"] = proof()
        if opts.native:
            import native
            evidence = gates[arch]["native"] = dict(status="failed")
            native.run(opts.native, arch, request, rows, result["replays"], evidence,
                       opts.omit_endpoint, opts.suppress_faults)
            if opts.omit_endpoint or opts.suppress_faults:
                raise ValueError("negative control unexpectedly passed")
            native.controls(opts.native, opts.model, arch, evidence)
            evidence["status"] = "passed"
            print(f"Q native {arch} passed {evidence['artifact']['sha256']}", file=sys.stderr)
        if opts.guest:
            gates[opts.guest]["guest"] = "failed"
            evidence = guest(opts.guest, opts.kernel, opts.initrd, opts.candidate, request)
            gates[opts.guest]["evidence"] = evidence
            check(request, rows, evidence["report"])
            gates[opts.guest]["guest"] = "passed"
        if opts.stock_port:
            result["stock"] = "failed"
            addresses = stock(opts.stock_port, opts.ca)
            compare(request["seed"], ["stock EndpointSlice"], [opts.expect_ip], addresses)
            result["stock"] = dict(observed=addresses, version=json.loads(subprocess.check_output(
                ["kubectl", "version", "--client", "-o", "json"]))["clientVersion"])
    except Exception as error:
        result["failure"] = error.args[0] if isinstance(error, ValueError) else str(error)
        raise
    finally:
        output = json.dumps(result, indent=2, sort_keys=True)
        if opts.report:
            opts.report.write_text(output + "\n")
        else:
            print(output)


if __name__ == "__main__":
    main()
