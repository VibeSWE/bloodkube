"""Single-key reference adapters. No reads of frozen outputs."""
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
LANES = "build store resource auth attempt lease endpoint trace".split()


def result(code, value="", effect="", retry="none"):
    return dict(code=code, value=value, effect=effect, retry=retry)


def store(rows):
    accepted = {}
    rev = floor = 0
    value = ""
    for r in rows:
        op, cursor, req = r["op"], r["revision"], r["request"]
        if op == "put":
            if req in accepted:
                yield result("duplicate", accepted[req])
            elif cursor != rev:
                yield result("conflict", str(rev), retry="reread")
            else:
                rev += 1
                accepted[req] = str(rev)
                value = r["value"]
                yield result("ok", str(rev), f'put {r["key"]}={value}@{rev}')
        elif op == "list":
            yield result("ok", f'{r["key"]}={value}@{rev}')
        elif op == "compact":
            floor = cursor
            yield result("ok", effect=f"floor {floor}")
        elif op == "watch" and cursor < floor:
            yield result("expired", str(floor), retry="relist")
        else:
            raise ValueError(r)


def produce(lane, rows):
    if lane == "store":
        yield from store(rows)
        return
    current = ""
    high = 0
    active_id = None
    for r in rows:
        if lane == "build":
            cluster = r["cluster"]
            if current:
                yield result("duplicate" if current == cluster else "clusterMismatch", current)
            else:
                current = cluster
                yield result("ok", cluster, f'install {r["role"]} {r["target"]} {cluster}')
        elif lane == "auth":
            allow = r["verb"] == "get" and r["principal"] == "system:node:" + r["assigned"]
            yield result("allow" if allow else "denied", r["uid"])
        elif lane in ("resource", "endpoint"):
            rev = r["revision"]
            if rev <= high:
                yield result("duplicate" if rev == high else "stale", current)
                continue
            if lane == "resource":
                op = r["op"]
                if op != "assign" and current != r["uid"]:
                    yield result("stale", current)
                    continue
                current = "" if op == "delete" else r["uid"]
                effect = f'{op} {r["uid"]}={r["value"]}@{rev}'
            else:
                state = r["state"]
                current = r["address"] if state == "ready" else ""
                effect = f'{state} {r["uid"]}@{rev}'
            high = rev
            yield result("ok", current, effect)
        elif lane in ("attempt", "lease"):
            attempt = r["attempt"]
            identity = (r["uid"], attempt, r.get("sandbox", r.get("node")))
            create, remove = ("assign", "exit") if lane == "attempt" else ("add", "delete")
            if r["op"] == remove and identity != active_id:
                yield result("stale", current)
            elif r["op"] == create and identity == active_id:
                yield result("duplicate", current)
            elif r["op"] == create and attempt > high:
                active_id = identity
                high = attempt
                if lane == "attempt":
                    current = f'{r["uid"]}/{high}'
                    yield result("ok", current, f"start {current}")
                else:
                    current = f"10.0.0.{high}"
                    yield result("ok", current, f'bind {r["sandbox"]}={current}')
            else:
                raise ValueError(f"outside {lane} fixture: {r}")
        elif lane == "trace":
            yield replay(**r)
        else:
            raise ValueError(lane)


def replay(seed, cut, power):
    # Stable bytes at power loss. Only newline-terminated records commit.
    wal = "A\nB" + ("" if cut == 2 else "\n")
    obs = ["sync-A", "ack-A"]
    obs += [["sync-B", "ack-B"], ["sync-B", "drop-B"], ["sync-fragment"]][cut]
    obs.append("crash")
    *records, tail = wal.split("\n")
    obs.extend("recover-" + key for key in records)
    mask = sum({"A": 1, "B": 2}[key] for key in records)
    if tail:
        obs.append("trim-" + tail)
    if "ack-B" not in obs:
        obs.append("retry-B")
        if "B" in records:
            obs.append("dedup-B")
        else:
            records.append("B")
            obs.append("sync-B")
        obs.append("ack-B")
    return dict(token=f"bt1_2_s4_{seed}_{cut}_{power}", recovered_mask=mask,
                observations=obs, final_wal="".join(k + "\n" for k in records),
                total=len(records), retry=["none", "dedup", "append"][cut])


def image(arch):
    # Embedded scratch metadata only. Hash exact UTF-8 strings without a newline.
    def encode(obj):
        return json.dumps(obj, sort_keys=True, separators=(",", ":"))

    def digest(blob):
        return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()

    config = encode(dict(architecture=arch, os="linux", rootfs=dict(type="layers", diff_ids=[])))
    descriptor = dict(mediaType="application/vnd.oci.image.config.v1+json",
                      size=len(config.encode()), digest=digest(config))
    manifest = encode(dict(schemaVersion=2, mediaType="application/vnd.oci.image.manifest.v1+json",
                           config=descriptor, layers=[]))
    return dict(target="linux/" + arch, config=config, manifest=manifest, digest=digest(manifest))


def generate(out):
    out.mkdir(parents=True, exist_ok=True)
    for lane in LANES:
        rows = json.loads((ROOT / "inputs" / (lane + ".json")).read_text())
        pack = dict(version=0, results=list(produce(lane, rows)))
        if lane == "trace":
            pack["workload"] = [image(arch) for arch in ("amd64", "arm64")]
        (out / (lane + ".json")).write_text(json.dumps(pack, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
