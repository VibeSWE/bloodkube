"""Exercise the S4 stale-update vector only against an in-process HTTP fixture."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading

from workload import compare


def conditional_update():
    vector = json.loads(Path(__file__).with_name("configmap.json").read_text())
    path = vector["path"]
    collection, name = path.rsplit("/", 1)
    trace = []
    stored = {}

    class Fixture(BaseHTTPRequestHandler):
        def body(self):
            if self.headers.get("Transfer-Encoding") != "chunked":
                return json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data = bytearray()
            while size := int(self.rfile.readline(), 16):
                data.extend(self.rfile.read(size))
                self.rfile.read(2)
            self.rfile.readline()
            return json.loads(data)

        def reply(self, code, data):
            trace.append([self.command, code])
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            self.reply(200, stored)

        def do_POST(self):
            stored.update(self.body())
            stored["metadata"]["resourceVersion"] = "opaque-a"
            self.reply(201, stored)

        def do_PUT(self):
            obj = self.body()
            if obj["metadata"]["resourceVersion"] != stored["metadata"]["resourceVersion"]:
                self.reply(409, dict(apiVersion="v1", kind="Status", status="Failure",
                                     code=409, reason="Conflict", message="stale resourceVersion"))
                return
            stored.update(obj)
            stored["metadata"]["resourceVersion"] = "opaque-b"
            self.reply(200, stored)

    with HTTPServer(("127.0.0.1", 0), Fixture) as server, tempfile.TemporaryDirectory() as home:
        def request(verb, url, obj=None):
            args = ["kubectl", "--kubeconfig=/dev/null", "--request-timeout=5s",
                    f"--server=http://127.0.0.1:{server.server_port}", verb, "--raw", url]
            if obj:
                args.extend(["-f", "-"])
            return subprocess.run(args, input=json.dumps(obj), text=True, capture_output=True,
                                  timeout=10, env=dict(HOME=home, PATH=os.environ["PATH"]))

        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            created = request("create", collection, dict(apiVersion="v1", kind="ConfigMap",
                              metadata=dict(name=name, namespace="default"), data=vector["initial"]))
            created.check_returncode()
            update = json.loads(created.stdout)
            update["data"] = vector["update"]
            request("replace", path, update).check_returncode()  # withhold response from retry
            retry = request("replace", path, update)
            if not retry.returncode or "Conflict" not in retry.stderr:
                raise ValueError("stock client missed stale update")
            final = request("get", path)
            final.check_returncode()
            compare(0, ["create", "update", "retry", "read"], vector["reference"], trace)
            compare(0, ["readback"], [vector["update"]], [json.loads(final.stdout)["data"]])
            return trace
        finally:
            server.shutdown()
            thread.join()
