"""Client and crash supervisor for the two-record S4 protocol."""
import argparse
import json
from pathlib import Path
import select
import signal
import subprocess
import tempfile


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def event(proc):
    require(select.select([proc.stdout], [], [], 45)[0], "missing writer barrier")
    return proc.stdout.readline().decode().strip().split(",")


def run(host, token, cut):
    with tempfile.TemporaryDirectory() as scratch:
        wal = Path(scratch, "s4.wal")
        args = dict(cwd=scratch, env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        with subprocess.Popen([host, "s4-v0", "write", token], bufsize=0, **args) as writer:
            try:
                events = event(writer)
                require(events == ["sync-A", "ack-A"], events)
                reply = event(writer)
                require(reply == (["sync-fragment"] if cut == 2 else ["sync-B", "ack-B"]), reply)
                if cut == 1:
                    reply[-1] = "drop-B"  # suppress success before client delivery
                events.extend(reply)
                image = wal.read_bytes()
                require(image == (b"A\nB" if cut == 2 else b"A\nB\n"), image)
            finally:
                writer.kill()
                writer.wait(timeout=45)
            require(writer.returncode == -signal.SIGKILL, writer.returncode)
        events.append("crash")
        require(wal.read_bytes() == image, "post-kill image changed")

        def restart(phase):
            raw = subprocess.run([host, "s4-v0", phase, token], check=True, timeout=45, **args).stdout
            require(wal.read_bytes() == b"A\nB\n", "invalid final WAL")
            return raw

        raw = restart("answered" if "ack-B" in events else "pending")
        result = json.loads(raw)
        result["observations"] = events + result["observations"]
        again = json.loads(restart("answered"))
        require(again == dict(result, observations=["recover-A", "recover-B"],
                              recovered_mask=3, retry="none"), again)
        return result, raw


def refusals(host, token):
    with tempfile.TemporaryDirectory() as scratch:
        wal = Path(scratch, "s4.wal")

        def refuse(phase, value):
            proc = subprocess.run([host, "s4-v0", phase, value], cwd=scratch, env={},
                                  capture_output=True, timeout=45)
            require(proc.returncode == 65 and not proc.stdout, (value, proc))

        for bad in ("bt1_2_xx_0_1_700", "bt1_2_s4_0_3_700", "bt1_2_s4_0_1_1000"):
            refuse("write", bad)
            require(not wal.exists(), "invalid token wrote WAL")
        for image, phase in [(b"X\nB", "pending"), (b"A\nB", "answered"),
                             (b"A\nB\nB\n", "pending"), (b"A\nB\n", "write")]:
            wal.write_bytes(image)
            refuse(phase, token)
            require(wal.read_bytes() == image, "refusal modified WAL")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("host", type=Path)
    host = parser.parse_args().host.resolve(strict=True)
    root = Path(__file__).resolve().parent.parent / "s3"
    inputs = json.loads((root / "inputs/trace.json").read_text())
    golden = json.loads((root / "golden/trace.json").read_text())
    lab = json.loads((root / "s4.json").read_text())
    require(golden["version"] == 0 and len(inputs) == len(golden["results"]) ==
            len(lab["cases"]) == 3 and {q["cut"] for q in inputs} == {0, 1, 2}, inputs)
    for q, expected, case in zip(inputs, golden["results"], lab["cases"]):
        token = "bt1_2_s4_{seed}_{cut}_{power}".format(**q)
        require(case["seed"] == q["seed"] and case["decisions"] == [q["cut"], q["power"]], q)
        first = run(host, token, q["cut"])
        require(first == run(host, token, q["cut"]), "replay diverged")
        actual = first[0]
        require(actual == expected and actual["token"] == token and
                all(actual[k] == case[k] for k in ("observations", "token", "recovered_mask"))
                and actual["final_wal"] == lab["final_wal"], actual)
        print("S4 twice SIGKILL + restart", json.dumps(actual, sort_keys=True))
    refusals(host, lab["cases"][0]["token"])
    print("S4 refused invalid tokens, corrupt or contradictory WAL and overwrite")


if __name__ == "__main__":
    main()
