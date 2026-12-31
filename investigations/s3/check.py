"""Compare adapter output with frozen bytes and the supplied S4 oracle."""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from extract import DEFAULT, PIN, extract
from produce import LANES, ROOT, generate


def compare(directory, exact=False):
    names = [directory.name] if directory.is_file() else [lane + ".json" for lane in LANES]
    if directory.is_file():
        directory = directory.parent
    for name in names:
        want = (ROOT / "golden" / name).read_bytes()
        got = (directory / name).read_bytes()
        if not exact:
            # Ignore formatting, preserve distinctions like true vs 1.
            want = json.dumps(json.loads(want), sort_keys=True)
            got = json.dumps(json.loads(got), sort_keys=True)
        if want != got:
            raise ValueError(f"{name}: incompatible v0 output")


def check_trace(directory):
    oracle = json.loads((ROOT / "s4.json").read_text())
    inputs = json.loads((ROOT / "inputs/trace.json").read_text())
    pack = json.loads((directory / "trace.json").read_text())
    assert len(inputs) == len(pack["results"]) == len(oracle["cases"]) == 3
    for q, r, case in zip(inputs, pack["results"], oracle["cases"]):
        assert q["seed"] == case["seed"] and [q["cut"], q["power"]] == case["decisions"]
        for key in ("token", "recovered_mask", "observations"):
            assert r[key] == case[key], (q, key)
        assert r["final_wal"] == oracle["final_wal"]
        assert r["total"] == sum(item["add"] for item in oracle["input"])
        assert r["retry"] == {0: "dedup", 1: "append", 3: "none"}[q["seed"]]
    assert [w["target"] for w in pack["workload"]] == ["linux/amd64", "linux/arm64"]
    for w in pack["workload"]:
        manifest = json.loads(w["manifest"])
        config = json.loads(w["config"])
        assert config["os"] + "/" + config["architecture"] == w["target"]
        assert manifest["config"]["size"] == len(w["config"].encode())
        for field, spec in [("manifest", w), ("config", manifest["config"])]:
            assert spec["digest"] == "sha256:" + hashlib.sha256(w[field].encode()).hexdigest()


def main():
    if not __debug__:
        raise RuntimeError("run without -O")
    if sys.argv[1:]:
        compare(Path(sys.argv[1]))
        print("adapter matches frozen output")
        return
    if DEFAULT.is_dir():
        assert extract(DEFAULT) == json.loads(PIN.read_text())
        print("four source digests and selected fields match")
    else:
        print("SKIP raw schema unavailable, checking frozen subset only")
    for line in (ROOT / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest, name
    with TemporaryDirectory() as scratch:
        for run in ("first", "second"):
            out = Path(scratch) / run
            generate(out)
            compare(out, exact=True)
            check_trace(out)
        print("two byte-identical runs, eight pairs, three S4 cases, two OCI descriptors")
        bad = out / "lease.json"
        pack = json.loads(bad.read_text())
        pack["results"][-1]["effect"] = "release s2"
        bad.write_text(json.dumps(pack))
        try:
            compare(out)
        except ValueError as error:
            assert str(error) == "lease.json: incompatible v0 output"
            print("rejected stale delete that releases replacement lease")
        else:
            raise AssertionError("accepted incompatible adapter")


if __name__ == "__main__":
    main()
