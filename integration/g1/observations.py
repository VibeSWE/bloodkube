"""Offline checks shared by the VM runner and the archived evidence reader."""
from collections import defaultdict
import json
import re

from guest_workload import KINDS, require, uid


def network(entry, recovered_uid="u6"):
    lines = entry.get("attempts", [])
    require(lines[:2] == ["NET 1 connect 203.0.113.1 443", "NET 1 sendto 203.0.113.1 53"],
            "missing blocked TCP/UDP controls")
    require(lines[-1] == f"NET end {len(lines)-1}", "incomplete network trace")
    ports = [int(line.split(":")[-1]) for line in entry["events"] if "loopback 127." in line]
    require(all(0 < p <= 65535 for p in ports), "invalid API port")
    local = {}
    traffic = defaultdict(list)
    for row in lines[2:-1]:
        match = re.fullmatch(r"NET ([1-9]\d*) (connect|sendto|sendmsg|sendmmsg) ([^ ]+) (\d+)", row)
        require(match and int(match[1]) > 1, f"invalid network event {row}")
        pid, op, ip, port = match.groups()
        port = int(port)
        if op == "connect" and ip == "127.0.0.1" and port in ports:
            require(pid not in local, "unexpected repeat API connection")
            local[pid] = port
        elif op == "connect" and (ip, port) in (("10.0.0.254", 53), ("10.0.0.1", 8080), ("10.96.0.1", 8081)):
            traffic[pid].append(port)
        elif op == "sendto" and ip in ("10.0.0.1", "10.0.0.2") and 32768 <= port <= 60999:
            traffic[pid].append(ip)
        else:
            raise ValueError(f"unexpected network destination {row}")
    if entry["phase"] in ("seed", "resume"):
        require(len(ports) == 1 and local, "cold API port")
        require(local.pop(next(iter(local))) == ports[0], "worker denial missing")
        require(sum(seq == [8080, 8081, 53, 8081] for seq in traffic.values()) == 1, "cold peer")
        require(sum(seq == [53, 8081] for seq in traffic.values()) == 1, "cold worker")
        require(sum(seq == [8080] for seq in traffic.values()) == 3, "cold forwarding")
        require(len(traffic) == 6 and ["10.0.0.2", "10.0.0.1"] in traffic.values(), "cold DNS")
        return embedded(entry["transcript"], local, ports, entry["phase"], recovered_uid)
    if entry["phase"] == "install":
        require(not local and not traffic, "installer attempted networking")
    else:
        # Both peer clients must reach a Pod directly, then the Service
        # numerically and by DNS. The workers also resolve the Service.
        require(sum(seq == [8080, 8081, 53, 8081] for seq in traffic.values()) == 2, "missing peer traffic")
        require(sum(seq == [53, 8081] for seq in traffic.values()) == 3, "worker traffic")
        require(sum(seq == [8080] for seq in traffic.values()) == 7, "forwarding traffic")
        replies = [seq for seq in traffic.values() if isinstance(seq[0], str)]
        require(sorted(replies) == [["10.0.0.2", "10.0.0.1"], ["10.0.0.2", "10.0.0.1", "10.0.0.1"]],
                "DNS reply destinations")
        require(len(traffic) == 14, "unexpected data plane activity")
        if entry["phase"] == "restart":
            require(list(local.values()) == ports[:2], "stock loopback control traffic")
        else:
            require(len(ports) == 2 and local, "embedded API ports")
            require(local.pop(next(iter(local))) == ports[0], "worker denial missing")
            embedded(entry.get("transcript", []), local, ports)


def embedded(lines, local, ports, cold=None, recovered_uid="u6"):
    """Validate real CLI stdout, error statuses and the API port used by each PID."""
    pos = 0
    port = ports[0]

    def command(args, code=0, count=1):
        nonlocal pos
        match = re.fullmatch(r"CLI (\d+) (\d+) (.+)", lines[pos] if pos < len(lines) else "")
        require(match and match[3] == args and int(match[2]) == code, f"expected CLI {args}")
        require(local.pop(match[1], None) == port, f"missing loopback call for {args}")
        pos += 1
        output = lines[pos:pos+count]
        require(len(output) == count and all(row.startswith("OUT ") for row in output), f"bad output for {args}")
        pos += count
        if args.startswith(("logs ", "exec ")):
            return output[0][4:]
        docs = [json.loads(row[4:]) for row in output]
        return docs if count > 1 else docs[0]

    def rejected(args, code):
        doc = command(args, 1)
        require(doc["kind"] == "Status" and doc["status"] == "Failure" and doc["code"] == code, args)

    def inventory(rv, current=None):
        rows = []
        for resource in KINDS:
            doc = command("get " + resource)
            require(doc["kind"].lower() == resource[:-1]+"list" and
                    doc["metadata"]["resourceVersion"] == str(rv), f"bad {resource} list")
            if not current:
                require(doc["items"] == [], f"leaked {resource}")
                continue
            obj, = doc["items"]
            require(obj["kind"]+"List" == doc["kind"], resource)
            rows.append(obj)
        if not current:
            return
        cfg, claim, app, rs, pod, svc, view = rows
        require([uid(obj) for obj in rows[:6]] == ["u1", "u2", "u4", "u5", current, "u3"], "object identity")
        require(cfg["data"] == {"message": "guest-config"} and claim["status"]["phase"] == "Bound", "inputs")
        require(app["status"]["readyReplicas"] == rs["status"]["readyReplicas"] == 1, "ready replicas")
        require(pod["status"]["phase"] == "Running" and pod["spec"]["nodeName"] == "n1", "pod")
        for parent, child in ((app, rs), (rs, pod), (svc, view)):
            ref, = child["metadata"]["ownerReferences"]
            require(ref["controller"] and ref["uid"] == uid(parent), "owner mismatch")
        target, = view["endpoints"]
        require(target["conditions"]["ready"] and target["targetRef"]["uid"] == current and
                target["addresses"] == ["10.0.0.1"], "stale endpoint")
        require(command("logs demo-0") == "A", "wrong log")
        require(command("exec demo-0 -- /probe inspect") ==
                f"uid={current} marker=u6 config=guest-config", "wrong live exec result")
        return rows

    def watch(start, create):
        count = 3 if create == 6 else 4
        docs = command(f"watch pods {start} {count}", count=count)
        if count == 4:
            removed = docs.pop(0)
            require(removed["type"] == "DELETED" and uid(removed["object"]) == "u6", "replacement deletion")
        for i, item in enumerate(docs):
            pod = item["object"]
            require(item["type"] == ("ADDED" if not i else "MODIFIED") and pod["kind"] == "Pod"
                    and uid(pod) == f"u{create}" and pod["metadata"]["resourceVersion"] == str(create+i)
                    and pod["spec"]["nodeName"] == ("n1" if i else "")
                    and pod["status"]["phase"] == ("Running" if i == 2 else "Pending")
                    and pod["status"]["conditions"] == [{"type": "Ready", "status": str(i == 2)}],
                    "embedded Pod watch")

    if cold != "resume":
        inventory(0)
        rejected("create -f deployment.json", 422)
        for i, file in enumerate(("config", "claim", "service", "deployment"), 1):
            require(uid(command(f"create -f {file}.json")) == f"u{i}", file)
        watch(3, 6)
        rejected("delete persistentvolumeclaims data", 409)
        rejected("delete configmaps settings", 409)
    original = inventory(17 if recovered_uid == "u14" else 11, recovered_uid)
    if cold:
        require(pos == len(lines) and not local, "unexpected cold CLI traffic")
        return original
    port = ports[1]
    for service in ("API", "worker"):
        require(inventory(11, "u6") == original, f"changed inventory after {service} restart")
    require(uid(command("delete pods demo-0")) == "u6", "deleted wrong Pod")
    watch(11, 14)
    inventory(17, "u14")
    for args, expected in (("deployments demo", "u4"), ("services svc", "u3"),
                           ("persistentvolumeclaims data", "u2"), ("configmaps settings", "u1")):
        require(uid(command("delete " + args)) == expected, "wrong cleanup target")
    inventory(24)
    require(pos == len(lines) and not local, "extra CLI output or unaccounted API connection")
