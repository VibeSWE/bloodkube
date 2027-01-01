"""Compare the original S4 lab with the S3 journal and the native crash oracle."""
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from crash_replay import validate


def run(binary, token=None, status=0):
    env = dict(os.environ)
    env.pop("S4_REPLAY", None)
    if token is not None:
        env["S4_REPLAY"] = token
    proc = subprocess.run([binary], env=env, stdout=subprocess.PIPE, text=True, timeout=30)
    if proc.returncode != status:
        raise RuntimeError((binary, token, proc.returncode, status))
    return proc.stdout.splitlines()


def main(model, journal):
    if not __debug__:
        raise RuntimeError("requires enabled assertions")
    oracle = json.loads((HERE / "s4.json").read_text())
    golden = json.loads((HERE / "golden/trace.json").read_text())
    upstream, records = run(model), run(journal)
    assert golden["version"] == 0
    assert len(upstream) == len(records) == len(oracle["cases"]) == len(golden["results"]) == 3
    for line, raw, case, expected in zip(upstream, records, oracle["cases"], golden["results"]):
        row = json.loads(raw)
        assert row["token"] == case["token"] and row["draws"] == case["decisions"]
        for _ in range(2):
            assert run(journal, row["token"]) == [raw], row["token"]
        assert len(row["replies"]) <= 1
        reply = row["replies"][0] if row["replies"] else None
        result, before, recovered, final = validate(
            case, row["events"], row["before"].encode(), row["batch"],
            row["recovered"].encode(), reply, row["final"].encode())
        assert result == expected and result["final_wal"] == oracle["final_wal"]
        fields = [case["seed"], *row["draws"], result["recovered_mask"],
                  ",".join(result["observations"]), row["token"]]
        assert line == " ".join(map(str, fields)), (line, fields)
        print(f'{row["token"]} mask={result["recovered_mask"]} retry={result["retry"]} '
              f'bytes={len(before)}/{len(recovered)}/{len(final)} strict=2 fresh=2')
    for bad in ("bt1_2_other_0_1_700", "bt1_2_s4_0_3_700", "bt1_2_s4_0_1_1000",
                "bt1_1_s4_0_1", "bt1_3_s4_0_1_700_0", "broken"):
        assert run(journal, bad, 2) == [], bad
    print("PASS: upstream lab, journal and frozen traces agree. Six invalid tokens rejected.")


if __name__ == "__main__":
    main(*sys.argv[1:])
