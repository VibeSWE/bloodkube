"""Drive the installed API using only stock kubectl, across guest barriers."""
import json
from pathlib import Path

from fixtures import PODS

HERE = Path(__file__).resolve().parent
KINDS = ("configmaps", "persistentvolumeclaims", "deployments", "replicasets",
         "pods", "services", "endpointslices")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def uid(obj):
    return obj["metadata"]["uid"]


class Workload:
    def __init__(self, kubectl):
        self.kubectl = kubectl

    def run(self, *args, body=None):
        proc = self.kubectl("-n", "ns", *args, body=body)
        if proc.returncode:
            raise RuntimeError(f"kubectl {args}: {proc.stderr}")
        return proc.stdout

    def rejected(self, reason, *args, body=None):
        proc = self.kubectl("-n", "ns", *args, body=body)
        require(proc.returncode and reason in proc.stderr, f"expected {reason} for {args}, got {proc.stderr}")

    def create(self, file):
        body = (HERE / (file + ".json")).read_text()
        doc = json.loads(self.run("create", "--validate=false", "-f", "-", "-o", "json", body=body))
        require(doc["kind"] == json.loads(body)["kind"] and uid(doc), "unexpected create result")
        return doc

    def inventory(self):
        return {kind: json.loads(self.run("get", kind, "-o", "json"))["items"] for kind in KINDS}

    def watch(self, action, previous=None):
        # Start at an acknowledged revision. The server serializes replay
        # and subscription so an immediate bind cannot escape observation.
        revision = json.loads(self.run("get", "--raw", PODS))["metadata"]["resourceVersion"]
        with self.kubectl("get", "--raw", PODS + "?watch=true&resourceVersion=" + revision, watch=True) as stream:
            try:
                action()
                expected = (["DELETED"] if previous else []) + ["ADDED", "MODIFIED", "MODIFIED"]
                current = None
                for index, step in enumerate(expected):
                    line = stream.stdout.readline()
                    if not line:
                        _, error = stream.communicate(timeout=5)
                        raise ValueError(f"Pod watch ended before Ready at {step}: {error.strip()}")
                    event = json.loads(line)
                    obj = event["object"]
                    rv = obj["metadata"]["resourceVersion"]
                    require(int(rv) > int(revision) and event["type"] == step, f"unexpected Pod event {event}")
                    revision = rv
                    if step == "DELETED":
                        require(uid(obj) == previous, "wrong Pod deleted")
                        continue
                    if step == "ADDED":
                        current = uid(obj)
                        require(current != previous and not obj["spec"]["nodeName"], "Pod creation")
                    require(uid(obj) == current, "watch changed Pod identity")
                    bound = step != "ADDED"
                    require(obj["spec"]["nodeName"] == ("n1" if bound else ""), "wrong binding")
                    ready = obj["status"]["phase"] == "Running"
                    require(obj["status"]["conditions"] == [{"type": "Ready", "status": str(ready)}],
                            "Pod readiness disagrees with phase")
                    require(ready == (index == len(expected) - 1), "unexpected Pod transition")
                    if ready:
                        require(bound and obj["status"]["podIP"] == "10.0.0.1", "Ready without address")
                        return current, rv
                    require(obj["status"]["phase"] == "Pending", "bad initial phase")
                raise ValueError("no Ready event")
            finally:
                stream.kill()

    def check(self, current):
        rows = self.inventory()
        require(all(len(rows[k]) == 1 for k in KINDS), f"incomplete inventory {rows}")
        cfg, claim, app, rs, pod, svc, view = [rows[k][0] for k in KINDS]
        require(cfg["data"]["message"] == self.message and claim["status"]["phase"] == "Bound", "inputs")
        require(uid(pod) == current and pod["status"]["phase"] == "Running", "live Pod")
        require(app["status"]["readyReplicas"] == rs["status"]["readyReplicas"] == 1, "ready replicas")
        for parent, child in ((app, rs), (rs, pod), (svc, view)):
            ref, = child["metadata"]["ownerReferences"]
            require(ref["controller"] and ref["uid"] == uid(parent), "owner mismatch")
        target, = view["endpoints"]
        require(target["conditions"]["ready"] and target["targetRef"]["uid"] == current and
                target["addresses"] == [pod["status"]["podIP"]], "stale endpoint")
        require(self.run("logs", "demo-0") == "A\n", "unexpected live log")
        out = self.run("exec", "demo-0", "--", "/probe", "inspect")
        require(out == f"uid={current} marker={self.original} config={self.message}\n", f"bad inspection {out}")
        return rows

    def step(self, phase):
        if phase == "deploy":
            self.baseline = self.inventory()
            require(not any(self.baseline.values()), "dirty initial inventory")
            self.rejected("request is invalid", "create", "--validate=false", "-f", "-",
                          body=(HERE / "deployment.json").read_text())
            self.message = self.create("config")["data"]["message"]
            self.create("claim")
            self.create("../c/service")
            self.original, rv = self.watch(lambda: self.create("deployment"))
            for kind, name in (("persistentvolumeclaim", "data"), ("configmap", "settings")):
                self.rejected("Conflict", "delete", kind, name, "--wait=false")
            self.rejected("BadRequest", "exec", "demo-0", "--", "/probe", "unsupported")
            self.live = self.check(self.original)
            return f"stock guard checks passed, created inputs and service, watched {self.original} Pending Bound Ready rv={rv} logs=A exec=verified"
        if phase in ("api-restarted", "worker-restarted"):
            require(self.check(self.original) == self.live, "object drift after " + phase)
            return f"stock {phase} {self.original} inventory logs exec unchanged"
        if phase == "replace":
            self.new, rv = self.watch(lambda: self.run("delete", "pod", "demo-0", "--wait=false"), self.original)
            rows = self.check(self.new)
            for kind in ("configmaps", "persistentvolumeclaims", "deployments", "replicasets", "services"):
                require(uid(rows[kind][0]) == uid(self.live[kind][0]), f"unexpected replacement of {kind}")
            return f"stock watched {self.new} Pending Bound Ready rv={rv} logs=A exec=verified marker={self.original}"
        require(phase == "cleanup", "unknown barrier")
        for kind, name in (("deployment", "demo"), ("service", "svc"),
                           ("persistentvolumeclaim", "data"), ("configmap", "settings")):
            self.run("delete", kind, name, "--wait=false")
        require(self.inventory() == self.baseline, "leaked API objects")
        return "stock cleanup inventory restored across seven resources"
