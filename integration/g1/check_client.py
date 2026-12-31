"""Verify that invalid admin commands and credentials fail locally."""
import argparse
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile

from boot import provision, require


def check(binary):
    with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
        root = Path(directory)
        provision(root)
        # Reserve an unused loopback port. An accepted command would return
        # a transport error instead of a usage or credential error.
        listener.bind(("127.0.0.1", 0))
        port = str(listener.getsockname()[1])

        def reject(args, status, cluster="red"):
            cmd = [binary, "kubectl", "--cluster", cluster, "--port", port, *args]
            result = subprocess.run(cmd, cwd=root, capture_output=True, timeout=5)
            require(result.returncode == status, f"{args} returned {result.returncode}, expected {status}")

        for args in (["exec", "demo-0", "--", "/probe", "unknown"], ["get", "pods", "ns/demo"],
                     ["delete", "pods"], ["watch", "pods", "0", "2"], ["watch", "pods", "2", "65"],
                     ["create", "-f", "ca.pem"]):
            reject(args, 64)
        reject(["get", "pods"], 77, cluster="blue")
        for suffix in ("pem", "key"):
            shutil.copy(root / ("worker." + suffix), root / ("admin." + suffix))
        reject(["get", "pods"], 77)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    check(parser.parse_args().binary.resolve(strict=True))
    print("PASS embedded command validation, cluster and worker credential rejection")
