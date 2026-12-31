"""One ordered plan and oracle for the fixture and disposable guest providers."""
import json


def compare(seed, actions, expected, actual):
    for i in range(max(len(expected), len(actual))):
        want = expected[i:i+1]
        got = actual[i:i+1]
        if json.dumps(want, sort_keys=True) != json.dumps(got, sort_keys=True):
            raise ValueError(dict(seed=seed, first_divergence=i, action=actions[i:i+1],
                                  expected=want, observed=got, trace=actual[:i+1]))


def fired(row):
    obs = row["observations"]
    hits = []
    if "drop-B" in obs and row["recovered_mask"] == 3 and row["retry"] == "dedup":
        hits.append("lost-reply")
    if "sync-fragment" in obs and "trim-B" in obs and row["recovered_mask"] == 1 and row["retry"] == "append":
        hits.append("torn-tail")
    return hits


def require(coverage):
    missing = {"lost-reply", "torn-tail"} - set(coverage)
    if missing:
        raise ValueError("unfired required faults: " + ", ".join(sorted(missing)))


def plan(seed, events):
    return dict(version=0, seed=seed, namespace="ns", service="svc",
                marker=f"q-{seed}", events=events, actions=[
                    "baseline", "plan", "install", "install", "reboot",
                    "sandbox", "enable-test-listener", "configmap", "claim",
                    "deployment", "service", "ready", "logs", "exec",
                    "pod-ip", "service-ip", "dns", "write", "restart-api",
                    "restart-worker", "replace", "delete", "inventory"])


def check(plan, reference, report):
    seed = plan["seed"]
    compare(seed, plan["events"], reference, report.get("endpoint", []))
    check_timeline(plan, report.get("timeline", []))


def check_timeline(plan, timeline):
    seed = plan["seed"]
    actions = plan["actions"]
    # Bind generated identities on first observation, then require continuity.
    expected = []
    for i, action in enumerate(actions):
        row = timeline[i] if i < len(timeline) else {}
        value = row.get("value") if isinstance(row, dict) else None

        def reject(description):
            raise ValueError(dict(seed=seed, first_divergence=i, action=[action],
                                  expected=description, observed=row, trace=timeline[:i+1]))

        want = True
        if action == "baseline":
            want = dict(images=[], helpers=[], external_network=False,
                        resources=[], local_only=True)
        elif action == "install" and actions[i-1] == "plan":
            identity = value
            if valid_ids(value, ["cluster", "node"]):
                want = identity
            else:
                reject("nonempty cluster and node IDs")
        elif action in ("install", "reboot"):
            want = identity
        elif action == "ready":
            running = value
            if valid_ids(value, ["pod", "container", "node"]) and value["node"] == identity["node"]:
                want = running
            else:
                reject("bound Pod and container IDs on installed node")
        elif action in ("restart-api", "restart-worker"):
            want = running
        elif action in ("endpoint", "replacement-endpoint"):
            want = ["10.0.0.1"]
        elif action == "withdraw":
            want = []
        elif action == "write":
            want = plan["marker"]
        elif action == "replace":
            if valid_ids(value, ["pod", "marker"]) and value["pod"] != running["pod"]:
                want = dict(pod=value["pod"], marker=plan["marker"])
            else:
                reject("new Pod UID with retained marker")
        elif action == "inventory":
            want = dict(resources=[], helpers=[], external_attempts=[], downloads=[],
                        injected_dns=False, synthetic_node=False)
        expected.append(dict(action=action, value=want))
        compare(seed, actions, expected, timeline[:i+1])
    compare(seed, actions, expected, timeline)


def valid_ids(value, keys):
    return (isinstance(value, dict) and sorted(value) == sorted(keys) and
            all(isinstance(v, str) and v.strip() for v in value.values()))


def simulate(plan, endpoint):
    # Scripted host responses. Only endpoint projection is a Blood provider here.
    identity = dict(cluster="red", node="n1")
    running = dict(pod="u1", container="s1", node="n1")
    values = {
        "baseline": dict(images=[], helpers=[], external_network=False,
                         resources=[], local_only=True),
        "install": identity, "reboot": identity, "ready": running,
        "restart-api": running, "restart-worker": running,
        "write": plan["marker"],
        "replace": dict(pod="u2", marker=plan["marker"]),
        "inventory": dict(resources=[], helpers=[], external_attempts=[], downloads=[],
                          injected_dns=False, synthetic_node=False),
    }
    return dict(endpoint=endpoint, timeline=[
        dict(action=a, value=values.get(a, True)) for a in plan["actions"]])


# The native subset shares the guest's identity and restart checks. Unlike
# the guest plan it observes the marker written by the embedded workload.
NATIVE = ["plan", "install", "install", "deployment", "service", "ready",
          "logs", "endpoint", "write", "restart-api", "restart-worker",
          "withdraw", "replace", "replacement-endpoint", "delete"]


def check_native(request, timeline):
    native = dict(request, actions=NATIVE)
    # Bind the expected marker to the first Pod, never to a replacement's
    # observed marker. Invalid/missing Ready rows are diagnosed by check().
    ready = timeline[NATIVE.index("ready"):NATIVE.index("ready")+1]
    if ready and isinstance(ready[0], dict) and isinstance(ready[0].get("value"), dict):
        native["marker"] = ready[0]["value"].get("pod")
    check_timeline(native, timeline)
