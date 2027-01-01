"""Exercise the generated unit commands against a disposable combined node."""
import os
from pathlib import Path
import select
import shlex
import subprocess as sp
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "lanes/F/ops/bkops.py"
ENROLL = ROOT / "lanes/F/enrollment/enroll.py"


def ready(proc, role):
    assert select.select([proc.stdout], [], [], 15)[0], role
    fields = proc.stdout.readline().decode().split()
    assert fields[:2] == ["ready", role], fields
    return int(fields[2])


def exercise(home, binary):
    state = home / ".local/state/bloodkube"
    issuer = home / "issuer"
    runtime = home / "run"
    runtime.mkdir(mode=0o700)
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", RUNTIME_DIRECTORY=str(runtime))

    def run(*args, cwd=home):
        sp.run(args, env=env, cwd=cwd, timeout=40, check=True)

    def tool(script, *args):
        run(sys.executable, "-I", "-B", script, *args)

    for _ in range(2):
        tool(OPS, "install", binary, "red", "n1", "combined")
    tool(ENROLL, "init-ca", issuer, "red")
    tool(ENROLL, "enroll", issuer, state)
    unit = home / ".config/systemd/user/bloodkube.service"
    commands = {k: shlex.split(v) for k, v in (line.split("=", 1) for line in
                unit.read_text().splitlines() if line.startswith("Exec"))}

    def service(directory):
        with sp.Popen(commands["ExecStart"], env=env, cwd=directory, stdout=sp.PIPE, bufsize=0) as proc:
            try:
                ready(proc, "server")
                ready(proc, "worker")
                run(binary, "doctor", cwd=directory)
                sp.run(commands["ExecStop"], cwd=directory, env=dict(env, MAINPID=str(proc.pid)),
                       timeout=30, check=True)
                assert proc.wait(timeout=10) == 0
            finally:
                if proc.poll() is None:
                    proc.kill()

    service(state)
    prior = (state/"server.pem").read_bytes()
    tool(ENROLL, "renew", issuer, state)
    assert prior != (state/"server.pem").read_bytes()
    service(state)
    archive, restored = home / "node.tar", home / "restored"
    tool(OPS, "backup", state, archive)
    tool(OPS, "verify", binary, archive)
    tool(OPS, "restore", binary, archive, restored)
    for name in ("identity", "intent", "api/store.wal", "api/controllers"):
        assert (restored/name).read_bytes() == (state/name).read_bytes()
    tool(ENROLL, "enroll", issuer, restored)
    service(restored)
    print("PASS installed unit commands, enrollment, renewal, restart, stopped backup and restored startup")


if __name__ == "__main__":
    if not __debug__ or os.geteuid() == 0:
        raise SystemExit("ordinary user and assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp), Path(sys.argv[1]).resolve(strict=True))
