"""Kill a private KVM guest before the disk acknowledges a selected WAL write."""
import argparse
import json
from pathlib import Path
import platform
import signal
import subprocess as sp
import sys
import tempfile
import uuid

from boot import ROOT, MACHINES, audit, boot, cold_identity, digest, link, observations, ramdisks, require, verify_trace
sys.path.insert(0, str(ROOT / 'lanes/A/power'))
from cache import Disk

# The durable prefix ends immediately before the named write.
CUTS = {7: "bind", 8: "ready", 12: "delete", 13: "withdraw", 14: "replace", 15: "rebind"}


def request(rv):
    return f'"request":"api-{rv}"'.encode()


class Cut:
    vm = None
    fired = False

    def __init__(self, work, image, rv):
        self.rv = rv
        self.socket = work / f"disk-{rv}.sock"
        self.disk = Disk(image, self.socket, self.intercept)

    def intercept(self, disk, pos, size):
        # Include the boundary when a JSON field straddles two sectors.
        token = request(self.rv)
        start = max(0, pos - len(token) + 1)
        offset = disk.live.find(token, start, pos + size + len(token) - 1)
        if offset == -1:
            return False
        require(request(self.rv - 1) in disk.stable, "prior commit not stable")
        require(token not in disk.stable, "cut too late")
        self.offset = offset
        self.vm.kill()
        self.fired = True
        return True

    def finish(self, entry, dest):
        disk = self.disk
        disk.finish()
        require(self.fired and entry["exit"] == -signal.SIGKILL, f"missed cut {self.rv}")
        require(disk.stable[1120] & 4, "expected ext4 journal recovery")
        entry.update(offset=self.offset, flushes=disk.flushes, dirty=len(disk.dirty),
                     discarded=request(self.rv).decode(), stable=request(self.rv-1).decode(),
                     unclean=True)
        dest.write_bytes(disk.stable)


def validate(report):
    require(report["status"] == "passed", "incomplete run")
    require([case["revision"] for case in report["cases"]] == list(CUTS), "missing or reordered cuts")
    install, = report["boots"]
    require(install["phase"] == "install" and install["exit"] == 0 and
            install["installed_sha256"] == report["artifact"]["sha256"], "installation mismatch")
    require(install["boot_id"] == verify_trace(report["arch"], "install", install["events"]), "installer trace")
    observations.network(install)
    ids = {install["boot_id"]}
    for case in report["cases"]:
        rv = case["revision"]
        uid = "u14" if rv > 12 else "u6"
        fault, recovery = case["cold_boots"]
        require(case["operation"] == CUTS[rv] and fault["phase"] == "embedded" and
                fault["exit"] == -signal.SIGKILL and fault["dirty"] > 0 and fault["flushes"] > 0
                and fault["offset"] > 0 and fault["unclean"] is True, "unconfirmed power loss")
        prefix, phase, before = fault["events"][0].split()
        require(prefix == "boot" and phase == "embedded" and str(uuid.UUID(before)) == before
                and before not in ids and "complete embedded" not in fault["events"], "invalid cut boot")
        ids.add(before)
        require(fault["discarded"] == request(rv).decode() and fault["stable"] == request(rv-1).decode(),
                "wrong WAL boundary")
        require(recovery["phase"] == "resume" and recovery["exit"] == 0 and
                recovery["installed_sha256"] == report["artifact"]["sha256"], "wrong recovered candidate")
        require(fault["initramfs"] == recovery["initramfs"], "changed recovery environment")
        boot_id, _ = cold_identity(recovery, uid)
        require(boot_id == recovery["boot_id"] and boot_id not in ids, "reused recovery boot")
        ids.add(boot_id)
        observations.network(recovery, uid)


def check_power_log(power, lines):
    install, = power["boots"]
    expected = install["events"] + install["attempts"]
    for case in power["cases"]:
        _, recovery = case["cold_boots"]
        expected.extend(recovery["events"])
        expected.extend(recovery["attempts"])
        expected.append(f"PASS power cut {case['revision']} {case['operation']}")
    require(lines == expected, "power log differs from evidence")


C7_SOURCE = "bab911c4c6f7b121eec44305a6a86a19293a0f39039237dec84452ffce162111"
C9_SOURCE = "ccfa18e8da20fd8adc030ade9cef1665b1c4460a6eb21ea8e19682b40636241a"

CURRENT_SOURCE = "69eb3ba92e436bf9c631b1df2c3d422dc31dc234303e6ac762a2bcc4ce92b9b5"


def check_candidate(power, guest, native, source=C7_SOURCE):
    require(native["artifact"]["source_sha256"] == source, "wrong staged sources")
    require(power["artifact"]["sha256"] == guest["artifact"]["sha256"] == native["artifact"]["sha256"],
            "power run used a different candidate")
    require(power["arch"] == guest["arch"] and power["kernel_sha256"] == guest["kernel_sha256"],
            "wrong power target or kernel")
    validate(power)


def exercise(args, report):
    arch = next(a for a, m in MACHINES.items() if m[0] == platform.machine())
    candidate, kernel = args.candidate.resolve(strict=True), args.kernel.resolve(strict=True)
    report.update(arch=arch, artifact=audit(candidate, arch), kernel_sha256=digest(kernel), boots=[], cases=[])
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        ramdisks(work, candidate, args.module, report["artifact"], kernel.parent.name)
        image = work / "node.img"
        with image.open("xb") as disk:
            disk.truncate(96 << 20)
        sp.run(["mkfs.ext4", "-q", "-F", image], check=True)
        boot(work, arch, kernel, "install", report)
        for rv, label in CUTS.items():
            pair = []
            case = dict(revision=rv, operation=label, cold_boots=pair)
            # Both boots append to this pair, regardless of the guest command line.
            trace = dict(artifact=report["artifact"], boots=pair, cold_boots=pair)
            report["cases"].append(case)
            cut = Cut(work, image.read_bytes(), rv)
            boot(work, arch, kernel, "embedded", trace, cut=cut)
            del cut
            boot(work, arch, kernel, "resume", trace,
                 recovered_uid="u14" if rv > 12 else "u6")
            print("PASS power cut", rv, label, flush=True)
    report["status"] = "passed"
    validate(report)


if __name__ == "__main__":
    link.isolate()
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--module", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = {}
    try:
        exercise(args, report)
    except Exception as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
