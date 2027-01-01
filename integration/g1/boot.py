"""Exercise the same offline installation with stock and embedded clients."""
import argparse
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "lanes/Q"), str(ROOT / "lanes/F")]
from providers import MACHINES, audit, digest
from fixtures import provision
import link
import observations


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def verify_trace(arch, phase, lines):
    """Accept only a complete, ordered trace from the specified boot."""
    identity = f"v0 red n1 combined linux/{arch} 0.0.28"
    expected = [f"boot {phase} ([a-f0-9-]{{36}})"]
    if phase == "install":
        expected.extend(["interfaces lo", "blank", "plan", "install " + re.escape(identity),
                         "duplicate " + re.escape(identity)])
    else:
        standalone = phase == "embedded"
        expected.extend(["loopback up", "recovered " + re.escape(identity),
                         "conflicting-node-denied", "interfaces lo" if standalone else r"interfaces lo eth0 192\.0\.2\.2/30"])
        preflight = r"sandbox preflight pid=[1-9]\d* namespaces=user,pid,mnt,net samples=3 marker=verified logs=ABC exit=37 cleaned"
        startup = [preflight, r"processes (\d+) (\d+) (\d+)", r"loopback 127\.0\.0\.1:(\d+)", "unassigned-denied"]
        expected.extend(startup)
        if not standalone:
            expected.extend(["local-only", "client connection refused", "stopped"])
            expected.extend(startup + [re.escape(link.LINK), "client mTLS required, stock kubectl discovered pods and read revision 0"])
        # On a blank WAL the Pod UID is the create revision. Each binding
        # and readiness update consumes one more durable revision.
        peer = re.escape("peer 10.0.0.2 pod=10.0.0.1 service=10.96.0.1 dns=svc.ns.svc.cluster.local uid=")
        runtime = r" pid=([1-9]\d+) net=([1-9]\d+) marker=([1-9]\d*)"
        def step(name, stock):
            expected.extend(["embedded " + name] if standalone else [name, "stock " + stock])

        step("deploy", "guard checks passed, created inputs and service, watched u6 Pending Bound Ready rv=8 logs=A exec=verified")
        expected.extend([peer + "u6", "running" + runtime, preflight, r"restarted loopback 127\.0\.0\.1:(\d+)"])
        step("api-restarted", "api-restarted u6 inventory logs exec unchanged")
        expected.append("after-api" + runtime)
        step("worker-restarted", "worker-restarted u6 inventory logs exec unchanged")
        expected.append("after-worker" + runtime)
        step("replace", "watched u14 Pending Bound Ready rv=16 logs=A exec=verified marker=u6")
        expected.extend([peer + "u14", "replacement" + runtime])
        step("cleanup", "cleanup inventory restored across seven resources")
        expected.extend([r"sandboxes reaped marker=([1-9]\d*) retained", "stopped"])
        if not standalone:
            expected.extend(["link-closed", "client connection refused"])
    expected.append(f"complete {phase}")
    identities = []
    for i, pattern in enumerate(expected):
        row = lines[i] if i < len(lines) else "(missing)"
        match = re.fullmatch(pattern, row)
        require(match, f"{phase} event {i} expected {pattern}, got {row}")
        if phase != "install" and pattern.endswith(runtime):
            identities.append(match.groups())
        if row.startswith("sandboxes reaped "):
            original, api, worker, replacement = identities
            require(original == api == worker, "live sandbox changed during recovery")
            require(original[0] != replacement[0] and original[1] != replacement[1], "sandbox reused")
            require(original[2] == replacement[2] == match[1], "claim marker inode changed")
    require(len(lines) == len(expected), f"{phase} extra events {lines[len(expected):]}")
    for i, row in enumerate(lines):
        if row.startswith("processes "):
            pids = [int(x) for x in row.split()[1:]]
            pids.append(int(lines[i-1].split("pid=")[1].split()[0]))
            require(min(pids) > 1 and len(set(pids)) == 4, "invalid process tree")
            require(0 < int(lines[i+1].split(":")[1]) <= 65535, "invalid listener port")
    return str(uuid.UUID(lines[0].split()[-1]))


def pack(root, archive):
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    with archive.open("wb") as stream:
        sp.run(["cpio", "--quiet", "-o", "-H", "newc", "--owner=0:0"], cwd=root,
               input=("\n".join(files) + "\n").encode(), stdout=stream, check=True)


def ramdisks(work, candidate, module, artifact, release):
    root = work / "root"
    root.mkdir()
    for path in ("proc", "sys", "dev", "disk", "usr/lib"):
        (root / path).mkdir(parents=True)
    sp.run(["cc", "-Os", "-static", "-Wall", "-Wextra", "-Werror",
            HERE / "init.c", "-o", root / "init"], check=True)
    loader, = artifact["loader"]
    (root / loader[1:]).parent.mkdir(exist_ok=True, parents=True)
    shutil.copy(loader, root / loader[1:])
    for lib in artifact["needed"]:
        shutil.copy(Path("/usr/lib") / lib, root / "usr/lib" / lib)
    if module:
        shutil.copy(module, root / "virtio_mmio.ko")
    modules = []
    for driver in ("virtio_net", "veth"):
        listed = sp.check_output(["modprobe", "--set-version", release, "--show-depends", driver], text=True)
        modules.extend(line for line in listed.splitlines() if line.startswith("insmod "))
    for i, line in enumerate(dict.fromkeys(modules)):
        src = Path(line.split()[1])
        dest = root / f"net-{i}.ko"
        if src.suffix == ".zst":
            with dest.open("wb") as out:
                sp.run(["zstd", "-dc", src], stdout=out, check=True)
        else:
            shutil.copy(src, dest)
    # Seal the second boot before staging any installer files or credentials.
    pack(root, work / "restart.cpio")
    shutil.copy(candidate, root / "candidate")
    provision(work)
    for name in ("ca.pem", "server.pem", "server.key", "worker.pem", "worker.key"):
        shutil.copy(work / name, root / name)
    pack(root, work / "install.cpio")
    # The admin leaf and manifests exist only on the standalone boot.
    for name in ("candidate", "ca.pem", "server.pem", "server.key", "worker.pem", "worker.key"):
        (root / name).unlink()
    client = root / "client"
    client.mkdir(mode=0o700)
    for name in ("ca.pem", "admin.pem", "admin.key"):
        shutil.copy(work / name, client / name)
    for name in ("config.json", "claim.json", "deployment.json", "../c/service.json"):
        shutil.copy(HERE / name, client)
    pack(root, work / "embedded.cpio")


def boot(work, arch, kernel, phase, report, cut=None, recovered_uid="u6"):
    cpu, machine, console, _ = MACHINES[arch]
    arm = arch == "arm64"
    device = "virtio-blk-device" if arm else "virtio-blk-pci"
    if arm:
        machine += ",gic-version=host"
    cold = phase in ("seed", "resume")
    disk = "cold.img" if cold else ("embedded.img" if phase == "embedded" else "node.img")
    archive = ("embedded" if cold else phase) + ".cpio"
    drive = f"file={disk}" if cut is None else f"file=nbd:unix:{cut.socket},cache=writeback"
    cmd = ["qemu-system-" + cpu, "-accel", "kvm", "-cpu", "host", "-machine", machine,
           "-m", "768", "-nodefaults", "-display", "none", "-monitor", "none",
           "-serial", "stdio", "-nic", "none", "-no-reboot", "-kernel", kernel,
           "-initrd", archive, "-append",
           f"console={console} quiet panic=-1 -- {phase} {int(time.time())}",
           "-drive", f"if=none,id=state,{drive},format=raw", "-device", device + ",drive=state"]
    if phase == "restart":
        link.tap()
        nic = "virtio-net-device" if arm else "virtio-net-pci"
        cmd += ["-netdev", "tap,id=client,ifname=g1,script=no,downscript=no",
                "-device", nic + ",netdev=client,mac=52:54:00:00:01:02"]
    entry = dict(phase=phase, initramfs=digest(work / archive))
    report["cold_boots" if cold else "boots"].append(entry)
    log = link.observe(work, cmd, entry, cut)
    if cut is not None:
        cut.finish(entry, work / "cold.img")
        return
    for line in entry["events"] + entry.get("attempts", []):
        print(line, flush=True)
    try:
        if cold:
            entry["boot_id"] = cold_identity(entry, recovered_uid)[0]
        else:
            entry["boot_id"] = verify_trace(arch, phase, entry["events"])
        observations.network(entry, recovered_uid)
        require(entry["exit"] == 0, f"QEMU {phase} exit {entry['exit']}")
        require(not any("Kernel panic" in line for line in log), "guest panicked")
    except (ValueError, KeyError, TypeError, IndexError):
        entry["serial_tail"] = log[-40:]
        raise
    installed = work / (phase + ".elf")
    sp.run(["debugfs", "-R", f"dump /bloodkube {installed.name}", disk],
           cwd=work, capture_output=True, check=True)
    entry["installed_sha256"] = digest(installed)
    require(entry["installed_sha256"] == report["artifact"]["sha256"], "installed binary changed")


def cold_identity(entry, uid="u6"):
    events = entry["events"]
    phase = entry["phase"]
    require(events[0].startswith(f"boot {phase} ") and events[-2:] == ["stopped", f"complete {phase}"],
            "incomplete cold boot")
    require("interfaces lo" in events and f"peer 10.0.0.2 pod=10.0.0.1 service=10.96.0.1 dns=svc.ns.svc.cluster.local uid={uid}" in events,
            "missing isolated peer probe")
    marker, = [int(row.split("=")[1]) for row in events if row.startswith("persistent marker=")]
    return str(uuid.UUID(events[0].split()[-1])), marker


def verify_cold(report):
    seed, resume = report["cold_boots"]
    require([seed["phase"], resume["phase"]] == ["seed", "resume"], "cold boot order")
    require(seed["initramfs"] == resume["initramfs"] == report["boots"][2]["initramfs"], "cold initramfs")
    ids = {b["boot_id"] for b in report["boots"]}
    inventories, markers = [], []
    for entry in (seed, resume):
        boot_id, marker = cold_identity(entry)
        require(entry["exit"] == 0 and boot_id == entry["boot_id"] and boot_id not in ids, "cold boot failed")
        require(entry["installed_sha256"] == report["artifact"]["sha256"], "cold binary changed")
        ids.add(boot_id)
        markers.append(marker)
        inventories.append(observations.network(entry))
    require(markers[0] == markers[1] and inventories[0] == inventories[1], "cold inventory or marker changed")


def exercise(args, report):
    arch = next(a for a, m in MACHINES.items() if m[0] == platform.machine())
    kernel = args.kernel.resolve(strict=True)
    candidate = args.candidate.resolve(strict=True)
    version = sp.check_output(["kubectl", "--kubeconfig=/dev/null", "version", "--client", "-o", "json"])
    report.update(arch=arch, kernel_sha256=digest(kernel), artifact=audit(candidate, arch),
                  credentials="disposable F issuer", network=link.NETWORK, accelerator="kvm",
                  kubectl=json.loads(version)["clientVersion"]["gitVersion"])
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        ramdisks(work, candidate, args.module, report["artifact"], args.release or kernel.parent.name)
        disk = work / "node.img"
        with disk.open("xb") as f:
            f.truncate(96 << 20)
        sp.run(["mkfs.ext4", "-q", "-F", disk], check=True)
        boot(work, arch, kernel, "install", report)
        # Preserve sparse extents on quota-limited tmpfs.
        sp.run(["cp", "--sparse=always", disk, work / "embedded.img"], check=True)
        if args.cold:
            sp.run(["cp", "--sparse=always", disk, work / "cold.img"], check=True)
        boot(work, arch, kernel, "restart", report)
        boot(work, arch, kernel, "embedded", report)
        if args.cold:
            report["cold_boots"] = []
            boot(work, arch, kernel, "seed", report)
            boot(work, arch, kernel, "resume", report)
            verify_cold(report)
            print("PASS cold reboot with bound Pod, identical API inventory and retained volume marker")
        require(len({b["boot_id"] for b in report["boots"]}) == 3, "repeated boot ID")
    report["install_reboot"] = "passed"
    report["sandbox_and_link"] = "passed"
    report["stock_lifecycle"] = "passed"
    report["embedded_lifecycle"] = "passed"
    report["network_attempts"] = "passed"
    report["g1"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--release", help="kernel module release, defaults to parent directory of kernel")
    parser.add_argument("--module", type=Path, help="matching uncompressed virtio_mmio.ko")
    parser.add_argument("--report", type=Path, required=True)
    link.isolate()
    args = parser.parse_args()
    report = dict(g1="failed", install_reboot="failed", sandbox_and_link="failed", stock_lifecycle="failed",
                  embedded_lifecycle="failed", network_attempts="failed", boots=[])
    try:
        exercise(args, report)
    except Exception as exc:
        report["first_failure"] = str(exc)
        raise
    finally:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
    print("PASS G1 stock and embedded lifecycles", report["arch"], report["artifact"]["sha256"])


if __name__ == "__main__":
    main()
