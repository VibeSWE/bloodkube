"""Run native A → B handoff and check the serialized output outside Blood."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from check import compare


def main():
    root = Path(__file__).resolve().parents[2]
    with TemporaryDirectory() as scratch:
        tmp = Path(scratch)
        output = tmp / "memory" / "store.json"
        durable = tmp / "disk" / "store.json"
        output.parent.mkdir()
        durable.parent.mkdir()
        wal = tmp / "store.wal"
        env = dict(os.environ, BLOOD_NO_VERDICT_CACHE="1")
        for name in ("S3_NEW_WAL", "S3_RESTART_WAL", "S3_STORE_OUTPUT", "S3_DURABLE_OUTPUT"):
            env.pop(name, None)
        subprocess.run(
            ["blood", "test", "-k", "s3 store", "--engine", "native"],
            cwd=root, check=True, env=dict(env, S3_STORE_OUTPUT=str(output),
                                           S3_DURABLE_OUTPUT=str(durable), S3_NEW_WAL=str(wal)),
        )
        for path in (output, durable):
            if not path.is_file():
                raise RuntimeError(f"native handoff test did not export {path}")
            compare(path)
        print("A → B: memory and disk each match all seven v0 responses")
        committed = wal.read_bytes()
        if len(committed.splitlines()) != 4:
            raise AssertionError("expected a header, two puts and one compaction")
        # A second native process gets the journal, the original cursor and requests.
        subprocess.run(
            ["blood", "test", "-k", "s3 store durable retry", "--engine", "native"],
            cwd=root, check=True, env=dict(env, S3_RESTART_WAL=str(wal)),
        )
        if wal.read_bytes() != committed:
            raise AssertionError("retries changed journal bytes")
        print("fresh process recovered receipts and rejected the expired cursor without appending")
        # Ensure an incompatible consumer retry is detected by the file checker.
        pack = json.loads(durable.read_text())
        pack["results"][-1]["retry"] = "none"
        durable.write_text(json.dumps(pack))
        try:
            compare(durable)
        except ValueError as error:
            if str(error) != "store.json: incompatible v0 output":
                raise
            print("rejected expired watch without relist")
        else:
            raise AssertionError("accepted incompatible retry")


if __name__ == "__main__":
    main()
