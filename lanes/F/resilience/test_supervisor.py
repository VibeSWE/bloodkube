"""Slow children must be waited for. Failed or hung ones must still be fatal."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shlex
import subprocess as sp
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SLOW = "worker-slow", "sandbox-slow", "drain-slow", "late-idle", "late-busy", "late-empty"
FATAL = ("worker-failed", "worker-hung", "sandbox-failed", "drain-failed", "drain-hung",
         "anchor-lost", "command-budget")


class Supervisor(unittest.TestCase):
    def test_children(self):
        host = Path(os.environ.get("HOST_C", HERE.parent/"host.c")).resolve()
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp)/"supervisor"
            sp.run([*shlex.split(os.environ.get("CC", "cc")), "-Wall", "-Wextra", "-Werror", "-O1",
                    f'-DHOST="{host}"', str(HERE/"supervisor.c"), "-o", str(exe)], check=True)

            def case(mode):
                root = Path(tmp)/mode
                root.mkdir(mode=0o700)
                return sp.run([exe], cwd=root, env=dict(os.environ, FAKE=mode), stdin=sp.DEVNULL,
                              capture_output=True, text=True, timeout=60)
            # Cases mostly sleep, so they share one wall-clock window.
            with ThreadPoolExecutor(len(SLOW + FATAL)) as pool:
                results = dict(zip(SLOW + FATAL, pool.map(case, SLOW + FATAL)))
        for mode, p in results.items():
            with self.subTest(mode):
                self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main()
