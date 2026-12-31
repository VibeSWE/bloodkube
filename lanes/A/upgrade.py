"""Optional local migration fixture using the actual pre-retention writer."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

BASE = "d326413ef21b60dbc12bc40a0a4b6e722c345085"


def put(i, size):
    return dict(op="put", key="hot", request=str(i), revision=i, value="x" * size)


def write(binary, db, commands):
    out = subprocess.run([binary, db], input=json.dumps(commands), text=True,
                         capture_output=True, check=True)
    return [json.loads(line)["outcome"]["code"] for line in out.stdout.splitlines()]


def build(source, target):
    target.mkdir()
    subprocess.run(["sh", "lanes/A/stage.sh", target], cwd=source, check=True)
    subprocess.run(["blood", "build", "--offline", "--opt", "1", "-o", "provider"], cwd=target, check=True)
    return target / "provider"


with tempfile.TemporaryDirectory() as tmp:
    os.environ["BLOOD_OFFLINE"] = "1"
    root = Path(tmp)
    prior = root / "prior"
    prior.mkdir()
    archive = subprocess.check_output(["git", "archive", BASE, "lanes/A", "s3_v0.blood"])
    subprocess.run(["tar", "-x", "-C", prior], input=archive, check=True)
    old = build(prior, root / "old")
    new = build(Path.cwd(), root / "new")
    db = root / "db"
    db.mkdir()
    small = [put(i, 1) for i in range(1030)]
    assert write(old, db, small) == ["ok"] * 1030
    assert write(new, db, small[5:7]) == ["stale", "duplicate"]
    for i in range(1030, 1290, 13):
        batch = [put(j, 65000) for j in range(i, i+13)]
        assert write(old, db, batch) == ["ok"] * 13
    assert (db / "store.wal").read_bytes()[:8] == b"BKAPACK1"
    probes = [small[265], small[266], put(1289, 65000), dict(put(1290, 1), op="put@1")]
    assert write(new, db, probes) == ["stale", "duplicate", "duplicate", "ok"]
    assert write(new, db, probes[-1:]) == ["duplicate"]
    print("legacy WAL (1030) and v1 checkpoint plus suffix (1290) passed")
