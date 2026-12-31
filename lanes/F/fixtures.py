"""Disposable test issuer for F and the integrated supervisor suite."""
from pathlib import Path
import subprocess
import tempfile


def provision(root):
    # Test-only issuer. CA private key stays outside the installed directory.
    with tempfile.TemporaryDirectory() as temp:
        def issue(*args):
            subprocess.run(["openssl", *args], cwd=temp, check=True, capture_output=True)
        issue("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
              "-noenc", "-days", "1", "-subj", "/CN=fixture", "-keyout", "ca.key",
              "-addext", "basicConstraints=critical,CA:TRUE", "-out", root/"ca.pem")
        for name, cn, org, purpose in [
                ("server", "server:n1", "red", "serverAuth"),
                ("worker", "system:node:n1", "red", "clientAuth"),
                ("foreign", "system:node:n1", "blue", "clientAuth")]:
            issue("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                  "-noenc", "-subj", f"/O={org}/CN={cn}", "-keyout", root/(name+".key"),
                  "-out", "leaf.csr")
            Path(temp, "ext").write_text("basicConstraints=critical,CA:FALSE\n"
                f"extendedKeyUsage=critical,{purpose}\nsubjectAltName=DNS:red.bk.test\n")
            issue("x509", "-req", "-in", "leaf.csr", "-CA", root/"ca.pem", "-CAkey",
                  "ca.key", "-days", "1", "-extfile", "ext", "-out", root/(name+".pem"))
