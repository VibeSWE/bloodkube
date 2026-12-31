"""Boot the offline installation prefix of G1 in two native KVM guests."""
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


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def verify_trace(arch, phase, lines):
    """Accept only a complete, ordered trace from the specified boot."""
    identity = f"v0 red n1 combined linux/{arch} 0.0.28"
    expected = [f"boot {phase} ([a-f0-9-]{{36}})", "interfaces lo"]
    if phase == "install":
        expected.extend(["blank", "plan", "install " + re.escape(identity),
                         "duplicate " + re.escape(identity)])
    else:
        expected.extend(["recovered " + re.escape(identity), "conflicting-node-denied",
                         r"processes (\d+) (\d+) (\d+)",
                         r"loopback 127\.0\.0\.1:(\d+)", "unassigned-denied", "stopped"])
    expected.append(f"complete {phase}")
    for i, pattern in enumerate(expected):
        row = lines[i] if i < len(lines) else "(missing)"
        require(re.fullmatch(pattern, row), f"{phase} event {i} expected {pattern}, got {row}")
    require(len(lines) == len(expected), f"{phase} extra events {lines[len(expected):]}")
    if phase == "restart":
        pids = [int(x) for x in lines[4].split()[1:]]
        require(min(pids) > 1 and len(set(pids)) == 3, "invalid process tree")
        require(0 < int(lines[5].split(":")[1]) <= 65535, "invalid listener port")
    return str(uuid.UUID(lines[0].split()[-1]))


def pack(root, archive):
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    with archive.open("wb") as stream:
        sp.run(["cpio", "--quiet", "-o", "-H", "newc", "--owner=0:0"], cwd=root,
               input=("\n".join(files) + "\n").encode(), stdout=stream, check=True)


def ramdisks(work, candidate, module, artifact):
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
    entry = dict(phase=phase, initramfs=digest(work / (phase + ".cpio")))
    report["boots"].append(entry)
    try:
        result = sp.run(cmd, cwd=work, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT,
                        timeout=60)
        output = result.stdout
        entry["exit"] = result.returncode
    except sp.TimeoutExpired as exc:
        output = exc.stdout or b""
        entry["exit"] = "timeout"
    log = output.decode(errors="replace").splitlines()
    entry["events"] = [line[3:] for line in log if line.startswith("G1 ")]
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
    report.update(arch=arch, kernel_sha256=digest(kernel), artifact=audit(candidate, arch),
                  credentials="disposable F issuer", network="no NIC", accelerator="kvm")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        ramdisks(work, candidate, args.module, report["artifact"])
        disk = work / "node.img"
        with disk.open("xb") as f:
            f.truncate(96 << 20)
        sp.run(["mkfs.ext4", "-q", "-F", disk], check=True)
        for phase in ("install", "restart"):
            boot(work, arch, kernel, phase, report)
        first, second = report["boots"]
        require(first["boot_id"] != second["boot_id"], "same boot ID after restart")
    report["install_reboot"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--module", type=Path, help="matching uncompressed virtio_mmio.ko")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = dict(g1="pending", install_reboot="failed", boots=[])
    try:
        exercise(args, report)
    except Exception as exc:
        report["first_failure"] = str(exc)
        raise
    finally:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
    print("PASS offline install and reboot", report["arch"], report["artifact"]["sha256"])


if __name__ == "__main__":
    main()
