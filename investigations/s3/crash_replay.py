"""Run S4 cuts on the native S3 journal without a runtime or external services."""
import argparse
import json
from pathlib import Path
import select
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TIMEOUT = 10


def build(directory, target=None):
    for name in ("package.blood", "lib.blood", "s3_v0.blood", "s3_store.blood",
                 "s3_journal.blood", "s3_cursor.blood"):
        shutil.copyfile(ROOT / name, directory / name)
    shutil.copyfile(HERE / "crash_worker.blood.in", directory / "main.blood")
    worker = directory / "worker"
    args = ["blood", "build", "bloodkube.main", "--offline", "--dev", "-o", worker]
    if target:
        args.extend(["--target", target])
    subprocess.run(args, cwd=directory, check=True)
    return worker


def crash(worker, path, cut):
    # Block on the child's pipe, never on a guessed time since launch.
    events = []
    with subprocess.Popen([worker, path, str(cut)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, bufsize=0) as child:
        try:
            for _ in range(5):
                if not select.select([child.stdout], [], [], TIMEOUT)[0]:
                    raise TimeoutError(f"worker missed barrier after {events}")
                marker = child.stdout.read(1)
                if marker == b"!":
                    break
                events.append({b"a": "sync-A", b"A": "ack-A", b"b": "sync-B",
                               b"B": "ack-B", b"t": "sync-fragment"}[marker])
            else:
                raise RuntimeError("missing crash barrier")
            if "sync-B" in events and "ack-B" not in events:
                events.append("drop-B")
            child.kill()
            assert child.wait(timeout=TIMEOUT) == -signal.SIGKILL
            assert child.stdout.read() == b""
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=TIMEOUT)
    return events + ["crash"]


def read_wal(data):
    header, *lines, tail = data.split(b"\n")
    assert json.loads(header) == {"format": 0, "generation": "s4-v0", "key": "counter"}
    records = []
    for i, line in enumerate(lines):
        crc, body = line.split(b" ", 1)
        assert int(crc) == zlib.crc32(body)
        req = json.loads(body)
        assert req == dict(op="put", key="counter", revision=i, request="AB"[i], value=str(i+1))
        records.append(req["request"])
    return records, tail


def invoke(worker, path, mode):
    return json.loads(subprocess.check_output([worker, path, mode], timeout=TIMEOUT))


def replay(worker, path, case):
    events = crash(worker, path, case["decisions"][0])
    before = path.read_bytes()
    batch = invoke(worker, path, "recover")
    recovered = path.read_bytes()
    reply = None if "ack-B" in events else invoke(worker, path, "retry")
    return validate(case, events, before, batch, recovered, reply, path.read_bytes())


def validate(case, events, before, batch, recovered, reply, final):
    cut, power = case["decisions"]
    token = f'bt1_2_s4_{case["seed"]}_{cut}_{power}'
    assert token == case["token"]
    committed, tail = read_wal(before)
    assert batch["code"] == 200 and batch["retry"] == "none"
    assert [e["item"] for e in batch["events"]] == [
        dict(key="counter", value=str(i+1)) for i in range(len(committed))]
    assert recovered == before[:len(before)-len(tail)]
    mask = sum({"A": 1, "B": 2}[key] for key in committed)
    events.extend("recover-" + key for key in committed)
    if tail:
        events.append("trim-B")
    retry = "none"
    if "ack-B" not in events:
        events.append("retry-B")
        assert reply is not None
        assert reply["value"] == "2" and reply["retry"] == "none"
        if reply["code"] == "duplicate":
            assert not reply["effect"] and final == recovered
            events.append("dedup-B")
            retry = "dedup"
        else:
            assert reply["code"] == "ok" and reply["effect"] == "put counter=2@2"
            events.append("sync-B")
            retry = "append"
        events.append("ack-B")
    else:
        assert reply is None and final == recovered
    ids, fragment = read_wal(final)
    assert ids == ["A", "B"] and not fragment
    # A torn record must have been exactly the final B minus its commit LF.
    assert final == (before + b"\n" if tail else before)
    assert events == case["observations"], (token, events, case["observations"])
    assert mask == case["recovered_mask"]
    result = dict(token=token, observations=events, recovered_mask=mask, retry=retry,
                  final_wal="".join(key + "\n" for key in ids), total=len(ids))
    return result, before, recovered, final


def main():
    if not __debug__:
        raise RuntimeError("run without -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path, help="run an already built native worker")
    args = parser.parse_args()
    if args.worker is None:
        version = subprocess.check_output(["blood", "--version"], text=True).strip()
        if not version.startswith("blood 0.0.28 "):
            raise RuntimeError(f"expected Blood 0.0.28, found {version}")
        print(version, flush=True)
    oracle = json.loads((HERE / "s4.json").read_text())
    golden = json.loads((HERE / "golden/trace.json").read_text())["results"]
    assert len(golden) == len(oracle["cases"]) == 3
    assert {tuple(c["decisions"]) for c in oracle["cases"]} == {(1, 700), (2, 519), (0, 561)}
    with TemporaryDirectory() as tmp:
        worker = args.worker.resolve() if args.worker else build(Path(tmp))
        for case, expected in zip(oracle["cases"], golden):
            runs = [replay(worker, Path(tmp) / f'{case["seed"]}-{i}.wal', case) for i in range(2)]
            assert runs[0] == runs[1], case["token"]
            result, before, recovered, final = runs[0]
            assert result == expected and result["final_wal"] == oracle["final_wal"]
            print(f'{result["token"]} x2 mask={result["recovered_mask"]} retry={result["retry"]} '
                  f'bytes={len(before)}/{len(recovered)}/{len(final)} observations={len(result["observations"])}')


if __name__ == "__main__":
    main()
