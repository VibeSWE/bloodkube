"""Generate the fixture projection from S3, without fetching upstream IR."""
import json
import sys
from pathlib import Path

s3 = Path("investigations/s3")
schema = json.loads((s3 / "schema.json").read_text())
print("namespace machinery")
for group in ("meta", "core", "apps"):
    messages = schema["files"][group + "_v1.json"]["messages"]
    for kind, fields in messages.items():
        for field, tag in fields.items():
            print(f"const {kind}_{field}: u64 = {tag}")

verbs = ["create", "get", "list", "watch", "update", "delete"]
def resource(kind, suffix="", actions=verbs):
    return dict(name=kind.lower()+"s"+suffix, namespaced=True, singularName="",
                kind="Binding" if suffix == "/binding" else kind, verbs=actions)

version = dict(groupVersion="apps/v1", version="v1")
apps = dict(apiVersion="v1", kind="APIGroup", name="apps",
            versions=[version], preferredVersion=version)
routes = {
    "/api": dict(apiVersion="v1", kind="APIVersions", versions=["v1"]),
    "/apis": dict(apiVersion="v1", kind="APIGroupList", groups=[apps]),
    "/apis/apps": apps,
}
for path, gv, kind in [("/api/v1", "v1", "Pod"), ("/apis/apps/v1", "apps/v1", "Deployment")]:
    entries = [resource(kind), resource(kind, "/status", ["get", "update"])]
    if kind == "Pod":
        entries.append(resource(kind, "/binding", ["create"]))
    routes[path] = dict(apiVersion="v1", kind="APIResourceList", groupVersion=gv, resources=entries)

print("pub fn discovery(path: str) -> str {")
for path, obj in routes.items():
    print('    if path ==', json.dumps(path), '{ return', json.dumps(json.dumps(obj)), '}')
print('    ""\n}')

# The integrated local controller also exposes JSON read models.
for kind in ("Service", "ConfigMap", "PersistentVolumeClaim"):
    routes["/api/v1"]["resources"].append(resource(kind, actions=["create", "delete", "list", "get", "watch"]))
for sub in ("log", "exec"):
    routes["/api/v1"]["resources"].append(resource("Pod", "/" + sub, ["get"]))
reads = ["get", "list", "watch"]
routes["/apis/apps/v1"]["resources"].append(resource("ReplicaSet", actions=reads))
gv = "discovery.k8s.io/v1"
dv = dict(groupVersion=gv, version="v1")
group = dict(apiVersion="v1", kind="APIGroup", name="discovery.k8s.io", versions=[dv], preferredVersion=dv)
routes["/apis"]["groups"].append(group)
routes["/apis/discovery.k8s.io"] = group
routes["/apis/"+gv] = dict(apiVersion="v1", kind="APIResourceList", groupVersion=gv,
                           resources=[resource("EndpointSlice", actions=reads)])
print("pub fn fullDiscovery(path: str) -> str {")
for path, obj in routes.items():
    print('    if path ==', json.dumps(path), '{ return', json.dumps(json.dumps(obj)), '}')
print('    ""\n}')

# The IR projection supplies names and field numbers. Types here describe
# just the selected JSON output, including the extra stock apps counters.
def record(name, fields, source=None):
    if source:
        group, message = source
        available = schema["files"][group + "_v1.json"]["messages"][message]
        assert fields.keys() <= available.keys()
    body = ", ".join(f"{key}: {value}" for key, value in fields.items())
    body = body.replace("namespace:", "r#namespace:")
    print(f"@derive(std.Json)\nstruct {name} {{ {body} }}")

record("Metadata", dict(name="str", namespace="str", uid="str", resourceVersion="str",
                        labels="Map<str,str>"), ("meta", "ObjectMeta"))
record("PodSpec", dict(nodeName="str"), ("core", "PodSpec"))
record("PodStatus", dict(phase="str"), ("core", "PodStatus"))
record("DeploymentSpec", dict(replicas="u64"))
record("DeploymentStatus", dict(readyReplicas="u64"))
for group, kind in [("core", "Pod"), ("apps", "Deployment")]:
    fields = dict(metadata="Metadata", spec=kind+"Spec", status=kind+"Status")
    assert fields.keys() <= schema["files"][group+"_v1.json"]["messages"][kind].keys()
    record(kind, dict(apiVersion="str", kind="str", **fields))

if sys.argv[1:] == ["--schema-only"]:
    sys.exit(0)

def fixtures(lane):
    inputs = json.loads((s3 / "inputs" / (lane+".json")).read_text())
    golden = json.loads((s3 / "golden" / (lane+".json")).read_text())
    assert golden["version"] == 0
    return list(zip(inputs, golden["results"], strict=True))

print('test "frozen S3 node decisions" {')
for row, outcome in fixtures("auth"):
    ns, name = row["key"].split("/")
    print(f'''    {{
        let obj = latest(fixture(), "Pod", "{ns}", "{name}")
        obj.uid = "{row['uid']}"
        obj.node = "{row['assigned']}"
        assert allowed("{row['principal']}", "{row['verb'].upper()}", "", obj) == {str(outcome['code']=='allow').lower()}
    }}''')
print("}")

# Translate the store's revision cases, keeping its request deduplication
# semantics separate from REST conditional updates.
def pod_body(name, rv):
    return json.dumps(json.dumps(dict(metadata=dict(name=name, resourceVersion=str(rv)))))

store = fixtures("store")
stale, stale_result = store[2]
watch, expired = store[-1]
assert stale_result["code"] == "conflict" and stale_result["retry"] == "reread"
assert expired["code"] == "expired" and expired["retry"] == "relist"
assert watch["op"] == "watch" and watch["key"] == stale["key"]
ns, name = watch["key"].split("/")
print(f'''test "S3 store conditional update and expired cursor translation" {{
    let db = fixture()
    let path = "/api/v1/namespaces/{ns}/pods"
    let data = {json.dumps(json.dumps(dict(metadata=dict(name=name))))}
    assert serve(mut db, "admin", request("POST", path, data)).code == 201
    let put = request("PUT", "$path/{name}", {pod_body(name, stale["revision"])})
    assert serve(mut db, "admin", put).code == 409
    assert db.history.len() == {stale_result['value']}
    put.body = {pod_body(name, stale_result["value"])}
    assert serve(mut db, "admin", put).code == 200
    compact(mut db)
    assert db.floor == {expired['value']}
    let req = request("GET", path, "")
    req.watch = true
    req.cursor = "{watch['revision']}"
    assert serve(mut db, "admin", req).code == 410
}}''')
