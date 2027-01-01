"""Replay the pinned decisions against the actual Linux candidate, outside the model."""
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess as sp
import sys
import tarfile
import tempfile

from providers import audit, digest
from workload import check_native, compare, fired, require

REPO = Path(__file__).resolve().parents[2]


def endpoint(binary, events, omit=False):
    # E owns a private user/network namespace, even for a projection-only run.
    commands = []
    for event in events:
        if omit and event["state"] == "ready":
            event = dict(event, address="")
        commands.append("endpoint " + json.dumps(event) + "\n")
    result = sp.run(["unshare", "-Urnpf", "--mount-proc", binary, "network"],
                    input="".join(commands), text=True, stdout=sp.PIPE, check=True, timeout=20)
    hello, *rows = result.stdout.splitlines()
    if hello != "ready":
        raise ValueError("E did not become ready")
    return [json.loads(row) for row in rows]


def store(binary, directory, op, name="", *, drop=False, limit=None):
    command = dict(op=op, revision=0, key=name, value=name, request=name)

    def short_write():
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    p = sp.run([binary, "store", directory], input=json.dumps([command]), text=True,
               stdout=sp.DEVNULL if drop else sp.PIPE, stderr=sp.PIPE, timeout=10,
               preexec_fn=short_write if limit is not None else None)
    if limit is not None:
        if not p.returncode or p.stdout:
            raise ValueError("short write unexpectedly acknowledged")
        return
    p.check_returncode()
    if not drop:
        return json.loads(p.stdout)


def replay(binary, draw, suppress=False):
    """Normalize real checksummed frames to the ordered S4 operation log."""
    cut = 0 if suppress else draw["cut"]
    with tempfile.TemporaryDirectory() as tmp:
        wal = Path(tmp, "store.wal")
        trace = []

        def expect(want, got):
            if want != got:
                raise ValueError(dict(seed=draw["seed"], first_divergence=len(trace),
                                      expected=want, observed=got, trace=trace))

        def put(name):
            r = store(binary, tmp, "put", name)
            expect(("ok", 1 if name == "A" else 2), (r["outcome"]["code"], r["cursor"]))
            trace.extend(["sync-" + name, "ack-" + name])

        def contents():
            r = store(binary, tmp, "watch")
            events = r["events"]
            expect("ok", r["outcome"]["code"])
            expect(len(events), r["cursor"])
            for i, row in enumerate(events, 1):
                expect((i, row["key"], False), (row["revision"], row["value"], row["deleted"]))
            return [row["key"] for row in events]

        put("A")
        prefix = wal.read_bytes()
        if cut == 2:
            # Only the first eight bytes of B's frame header fit. A must
            # reject the proposal. Persist the actual short write for recovery.
            store(binary, tmp, "put", "B", limit=len(prefix)+8)
            with wal.open("rb") as stream:
                os.fsync(stream.fileno())
            expect(len(prefix)+8, wal.stat().st_size)
            expect(True, prefix == wal.read_bytes()[:-8])
            trace.append("sync-fragment")
        elif cut == 1:
            store(binary, tmp, "put", "B", drop=True)
            trace.extend(["sync-B", "drop-B"])
        else:
            put("B")
        # Each store call starts a new process. No membership or dedup cache
        # crosses this recovery boundary.
        trace.append("crash")
        recovered = contents()
        trace.extend("recover-" + name for name in recovered)
        if cut == 2:
            expect(True, prefix == wal.read_bytes())
            trace.append("trim-B")
        retry = "none"
        if cut:
            trace.append("retry-B")
            if cut == 1:
                before = wal.read_bytes()
                r = store(binary, tmp, "put", "B")
                expect(("duplicate", 2), (r["outcome"]["code"], r["cursor"]))
                expect(True, before == wal.read_bytes())
                trace.extend(["dedup-B", "ack-B"])
                retry = "dedup"
            else:
                put("B")
                retry = "append"
        final = contents()
        return dict(token="bt1_2_s4_{seed}_{cut}_{power}".format(**draw),
                    observations=trace, recovered_mask=sum({"A": 1, "B": 2}[k] for k in recovered),
                    final_wal="".join(k+"\n" for k in final), total=len(final), retry=retry)


def fault_sweep(binary, runs, suppress):
    rows = []
    baseline = next(case["result"] for case in runs if case["draw"]["cut"] == 0)
    hits = []
    for case in runs:
        draw = case["draw"]
        seed = draw["seed"]
        control = replay(binary, draw, True)
        compare(seed, ["control"], [dict(baseline, token=case["result"]["token"])], [control])
        row = control if suppress else replay(binary, draw)
        replayed = replay(binary, draw, suppress)
        compare(seed, row["observations"], row["observations"], replayed["observations"])
        compare(seed, ["repeat"], [row], [replayed])
        if not suppress:
            ref = case["result"]
            compare(seed, ref["observations"], ref["observations"], row["observations"])
            compare(seed, ["S4"], [ref], [row])
        hits.extend(fired(row))
        rows.append(dict(draw=draw, coverage=fired(row), result=row))
    try:
        require(hits)
    except ValueError as error:
        raise ValueError(dict(reason=str(error), trace=rows)) from error
    return rows


def exercise(binary, name, evidence):
    proc = sp.run([REPO / "integration/exercise", name], cwd=binary.parent, text=True,
                  stdout=sp.PIPE, stderr=sp.STDOUT, timeout=210)
    print(proc.stdout, file=sys.stderr, end="")
    rows = proc.stdout.splitlines()
    if name == "c":
        evidence["timeline"] = [json.loads(row[9:]) for row in rows if row.startswith("Q_ACTION ")]
    if proc.returncode:
        raise ValueError(dict(seed=evidence["seed"], suite=name, exit=proc.returncode, tail=rows[-20:],
                              trace=evidence.get("timeline", [])))


def source_digest(stage):
    # Compare portable build inputs across targets. The compiled OCI
    # payload, vendor libraries and generated image.h are target-specific.
    paths = sorted([*stage.glob("*.blood"), *stage.glob("*.c")])
    if not {"main.blood", "package.blood", "probe.c"}.issubset(p.name for p in paths):
        raise ValueError("missing staged sources")
    rows = [(p.name, digest(p)) for p in paths]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def run(binary, arch, plan, expected, runs, evidence, omit, suppress):
    binary = binary.resolve(strict=True)
    if binary.name != "bloodkube":
        raise ValueError("expected staged bloodkube executable")
    artifact = audit(binary, arch)
    artifact["source_sha256"] = source_digest(binary.parent)
    print("Q staged sources", artifact["source_sha256"], file=sys.stderr)
    image = binary.with_name("image.tar")
    with tarfile.open(image) as archive:
        desc, = json.load(archive.extractfile("index.json"))["manifests"]
    if desc["platform"] != dict(architecture=arch, os="linux") or image.read_bytes() not in binary.read_bytes():
        raise ValueError("wrong embedded image for " + arch)
    artifact.update(oci_manifest=desc["digest"], layout_sha256=digest(image))
    evidence.update(artifact=artifact, suites={}, seed=plan["seed"], runs_per_draw=2,
                    manifests={f: digest(binary.with_name(f)) for f in ("deployment.json", "service.json")})
    missing = [tool for tool in ("unshare", "kubectl", "openssl", "ip", "ss", "timeout")
               if not shutil.which(tool)]
    if missing:
        raise ValueError(dict(missing_tools=missing))
    events = plan["events"]
    rows = endpoint(binary, events, omit)
    compare(plan["seed"], events, expected, rows)
    evidence["endpoint"] = rows
    try:
        compare(plan["seed"], events, expected, endpoint(binary, events, True))
    except ValueError as error:
        diff = error.args[0]
        if diff["first_divergence"] != 0 or diff["observed"][0]["value"] != "":
            raise
        evidence["missing_endpoint_control"] = diff
    else:
        raise ValueError("missing endpoint escaped candidate check")
    evidence["replays"] = fault_sweep(binary, runs, suppress)
    for name in ("c", "b", "f", "de", "ae"):
        exercise(binary, name, evidence)
        if name == "c":
            check_native(plan, evidence["timeline"])
        if digest(binary) != artifact["sha256"]:
            raise ValueError("candidate changed during " + name)
        evidence["suites"][name] = "passed"
    evidence["stock_mtls"] = json.loads(sp.check_output(
        ["kubectl", "version", "--client", "-o", "json"]))["clientVersion"]["gitVersion"]


def controls(binary, model, arch, good):
    """Verify actual CLI exit codes using the same two executables."""
    def failure(name):
        with tempfile.TemporaryDirectory() as scratch:
            report = Path(scratch, "failure.json")
            p = sp.run([sys.executable, "-B", Path(__file__).with_name("verify.py"),
                        model, "--native", binary, "--report", report, "--" + name],
                       capture_output=True, text=True, timeout=150)
            if p.returncode != 1 or not report.is_file():
                raise ValueError(dict(unexpected_control=name, exit=p.returncode, error=p.stderr[-1024:]))
            data = json.loads(report.read_bytes())
        gate = data["gates"][arch]
        if (gate["simulation"] != "passed" or gate["native"]["status"] != "failed" or
                gate["native"]["artifact"] != good["artifact"]):
            raise ValueError("failure outside the native candidate: " + name)
        return data["failure"]

    missing = failure("omit-endpoint")
    if (missing != good["missing_endpoint_control"] or missing["seed"] != 0 or
            missing["first_divergence"] != 0 or missing["observed"][0]["value"] != ""):
        raise ValueError("wrong endpoint divergence")
    silent = failure("suppress-faults")
    if (silent["reason"] != "unfired required faults: lost-reply, torn-tail" or
            [r["draw"] for r in silent["trace"]] != [r["draw"] for r in good["replays"]] or
            any(r["coverage"] for r in silent["trace"])):
        raise ValueError("wrong silent sweep failure")
    good["controls"] = dict(missing_endpoint="rejected", unfired_faults="rejected",
                            missing_coverage=silent["reason"])
    print("PASS native controls", arch, "missing endpoint seed=0 action=0 and both unfired faults rejected",
          file=sys.stderr)
