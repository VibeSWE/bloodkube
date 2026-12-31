"""Check G1 installation, sandbox preflight and stock kubectl in two native KVM boots."""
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
        expected.extend(["loopback up", "recovered " + re.escape(identity),
                         "conflicting-node-denied", r"interfaces lo eth0 192\.0\.2\.2/30"])
        preflight = r"sandbox preflight pid=[1-9]\d* namespaces=user,pid,mnt,net samples=3 marker=verified logs=ABC exit=37 cleaned"
        startup = [preflight, r"processes (\d+) (\d+) (\d+)", r"loopback 127\.0\.0\.1:(\d+)", "unassigned-denied"]
        expected.extend(startup + ["local-only", "client connection refused", "stopped"])
        expected.extend(startup + [re.escape(link.LINK), "client mTLS required, stock kubectl discovered pods and read revision 0"])
        # On a blank WAL the Pod UID is the create revision. Each binding
        # and readiness update consumes one more durable revision.
        peer = re.escape("peer 10.0.0.2 pod=10.0.0.1 service=10.96.0.1 dns=svc.ns.svc.cluster.local uid=")
        runtime = r" pid=([1-9]\d+) net=([1-9]\d+) marker=([1-9]\d*)"
        expected.extend([
            "deploy", "stock guard checks passed, created inputs and service, watched u6 Pending Bound Ready rv=8 logs=A exec=verified",
            peer + "u6", "running" + runtime, preflight,
            "api-restarted", "stock api-restarted u6 inventory logs exec unchanged", "after-api" + runtime,
            "worker-restarted", "stock worker-restarted u6 inventory logs exec unchanged", "after-worker" + runtime,
            "replace", "stock watched u14 Pending Bound Ready rv=16 logs=A exec=verified marker=u6",
            peer + "u14", "replacement" + runtime, "cleanup", "stock cleanup inventory restored across seven resources",
            r"sandboxes reaped marker=([1-9]\d*) retained", "stopped", "link-closed", "client connection refused"])
    expected.append(f"complete {phase}")
    identities = []
    for i, pattern in enumerate(expected):
        row = lines[i] if i < len(lines) else "(missing)"
        match = re.fullmatch(pattern, row)
        require(match, f"{phase} event {i} expected {pattern}, got {row}")
        if phase == "restart" and pattern.endswith(runtime):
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


def boot(work, arch, kernel, phase, report):
    cpu, machine, console, _ = MACHINES[arch]
    arm = arch == "arm64"
    device = "virtio-blk-device" if arm else "virtio-blk-pci"
    if arm:
        machine += ",gic-version=host"
    cmd = ["qemu-system-" + cpu, "-accel", "kvm", "-cpu", "host", "-machine", machine,
           "-m", "768", "-nodefaults", "-display", "none", "-monitor", "none",
           "-serial", "stdio", "-nic", "none", "-no-reboot", "-kernel", kernel,
           "-initrd", phase + ".cpio", "-append",
           f"console={console} quiet panic=-1 -- {phase} {int(time.time())}",
           "-drive", "if=none,id=state,file=node.img,format=raw", "-device", device + ",drive=state"]
    if phase == "restart":
        link.tap()
        nic = "virtio-net-device" if arm else "virtio-net-pci"
        cmd += ["-netdev", "tap,id=client,ifname=g1,script=no,downscript=no",
                "-device", nic + ",netdev=client,mac=52:54:00:00:01:02"]
    entry = dict(phase=phase, initramfs=digest(work / (phase + ".cpio")))
    report["boots"].append(entry)
    log = link.observe(work, cmd, entry)
    for line in entry["events"]:
        print(line, flush=True)
    try:
        entry["boot_id"] = verify_trace(arch, phase, entry["events"])
        require(entry["exit"] == 0, f"QEMU {phase} exit {entry['exit']}")
        require(not any("Kernel panic" in line for line in log), "guest panicked")
    except ValueError:
        entry["serial_tail"] = log[-40:]
        raise
    installed = work / (phase + ".elf")
    sp.run(["debugfs", "-R", f"dump /bloodkube {installed.name}", "node.img"],
           cwd=work, capture_output=True, check=True)
    entry["installed_sha256"] = digest(installed)
    require(entry["installed_sha256"] == report["artifact"]["sha256"], "installed binary changed")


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
        for phase in ("install", "restart"):
            boot(work, arch, kernel, phase, report)
        first, second = report["boots"]
        require(first["boot_id"] != second["boot_id"], "same boot ID after restart")
    report["install_reboot"] = "passed"
    report["sandbox_and_link"] = "passed"
    report["stock_lifecycle"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--release", help="kernel module release, defaults to parent directory of kernel")
    parser.add_argument("--module", type=Path, help="matching uncompressed virtio_mmio.ko")
    parser.add_argument("--report", type=Path, required=True)
    link.isolate()
    args = parser.parse_args()
    report = dict(g1="pending", install_reboot="failed", sandbox_and_link="failed", stock_lifecycle="failed", boots=[])
    try:
        exercise(args, report)
    except Exception as exc:
        report["first_failure"] = str(exc)
        raise
    finally:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
    print("PASS stock kubectl lifecycle", report["arch"], report["artifact"]["sha256"])


if __name__ == "__main__":
    main()
