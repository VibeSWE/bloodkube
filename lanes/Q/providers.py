"""Opt-in providers. No host install, default Kubernetes context or guest uplink."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

MACHINES = {"amd64": ("x86_64", "q35", "ttyS0", "Advanced Micro Devices X86-64"),
            "arm64": ("aarch64", "virt", "ttyAMA0", "AArch64")}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit(binary, arch):
    info = subprocess.check_output(["readelf", "-hldW", binary], text=True,
                                   env=dict(os.environ, LC_ALL="C"))
    machine = re.search(r"Machine:\s+(.+)", info)
    if not machine or machine[1].strip() != MACHINES[arch][3] or "ELF64" not in info:
        raise ValueError(f"wrong architecture for {arch}")
    needed = re.findall(r"Shared library: \[(.*?)\]", info)
    loader = re.findall(r"Requesting program interpreter: (.*?)\]", info)
    if "(RPATH)" in info or "(RUNPATH)" in info:
        raise ValueError("unexpected runtime dependency: embedded library search path")
    check_dependencies(arch, loader, needed)
    return dict(sha256=digest(binary), loader=loader, needed=needed)


def check_dependencies(arch, loader, needed):
    allowed = {"libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2",
               "librt.so.1", "libgcc_s.so.1"}
    system = {"amd64": "/lib64/ld-linux-x86-64.so.2", "arm64": "/lib/ld-linux-aarch64.so.1"}
    # Static OpenSSL can reference the architecture's own dynamic loader.
    if loader == [system[arch]]:
        allowed.add(Path(system[arch]).name)
    if (not isinstance(needed, list) or not all(isinstance(n, str) for n in needed)
            or set(needed) - allowed or loader not in ([], [system[arch]])):
        raise ValueError(f"unexpected runtime dependency: {loader} {needed}")


def guest(arch, kernel, initrd, candidate, plan):
    cpu, machine, console, _ = MACHINES[arch]
    command = "qemu-system-" + cpu
    if not shutil.which(command):
        raise RuntimeError("missing " + command)
    with tempfile.TemporaryDirectory() as scratch:
        base = Path(scratch)
        for name, path in (("kernel", kernel), ("initrd", initrd), ("candidate", candidate)):
            if not path.is_file():
                raise ValueError(f"missing {name}")
            shutil.copyfile(path, base / name)
        artifact = audit(base / "candidate", arch)
        request = dict(plan=plan, arch=arch, sha256=artifact["sha256"])
        (base / "plan").write_text(json.dumps(request))
        with (base / "blank").open("wb") as disk:
            disk.truncate(4 << 30)
        output = subprocess.check_output([
            command, "-machine", machine, "-cpu", "max", "-m", "2048",
            "-display", "none", "-monitor", "none", "-serial", "stdio", "-nic", "none",
            "-kernel", "kernel", "-initrd", "initrd", "-append", "console=" + console,
            "-drive", "file=blank,format=raw,if=virtio",
            "-fw_cfg", "name=opt/q/plan,file=plan",
            "-fw_cfg", "name=opt/q/candidate,file=candidate"],
            cwd=base, stdin=subprocess.DEVNULL, timeout=900)
        lines = [line[9:] for line in output.splitlines() if line.startswith(b"Q_REPORT ")]
        if len(lines) != 1:
            raise ValueError("expected one serial Q_REPORT before poweroff")
        report = json.loads(lines[0])
        if report["request"] != request:
            raise ValueError("candidate, target or workload mismatch")
        return dict(artifact=artifact, kernel=digest(base/"kernel"),
                    initrd=digest(base/"initrd"), report=report)


def stock(port, ca=None):
    # Read only. No discovery, inherited credentials, plugins, proxies or writes.
    if not 1 <= port <= 65535:
        raise ValueError("invalid isolated port")
    with tempfile.TemporaryDirectory() as home:
        args = ["kubectl", "--kubeconfig=/dev/null", "--request-timeout=5s",
                f"--server={'https' if ca else 'http'}://127.0.0.1:{port}"]
        if ca:
            args.append("--certificate-authority=" + str(ca.resolve(strict=True)))
        path = "/apis/discovery.k8s.io/v1/namespaces/ns/endpointslices"
        env = dict(HOME=home, PATH=os.environ["PATH"])
        data = subprocess.check_output(args + ["get", "--raw", path],
                                       env=env, timeout=10)
        return ready_addresses(json.loads(data))


def ready_addresses(slices):
    if slices["kind"] != "EndpointSliceList":
        raise ValueError("expected EndpointSliceList")
    return [addr for item in slices["items"]
            if item["metadata"]["labels"].get("kubernetes.io/service-name") == "svc"
            for ep in item["endpoints"] if ep["conditions"].get("ready") is True
            and not ep["conditions"].get("terminating")
            for addr in ep["addresses"]]


def disk_replay(draw):
    """Fresh regular file, real fsync and reopen, simulated interruption."""
    with tempfile.TemporaryDirectory() as scratch:
        wal = Path(scratch) / "wal"
        events = []

        def append(frame, event):
            with wal.open("ab", buffering=0) as stream:
                if stream.write(frame) != len(frame):
                    raise IOError("short fixture write")
                os.fsync(stream.fileno())
            events.append(event)

        append(b"A\n", "sync-A")
        events.append("ack-A")
        cut = draw["cut"]
        if cut == 2:
            append(b"B", "sync-fragment")
        else:
            append(b"B\n", "sync-B")
            events.append("drop-B" if cut == 1 else "ack-B")
        events.append("crash")
        data = wal.read_bytes()
        frames = data.split(b"\n")
        tail = frames.pop()
        if frames not in ([b"A"], [b"A", b"B"]) or tail not in (b"", b"B"):
            raise ValueError("invalid fixture prefix")
        events.extend("recover-" + f.decode() for f in frames)
        mask = sum({b"A": 1, b"B": 2}[f] for f in frames)
        if tail:
            with wal.open("r+b") as stream:
                stream.truncate(len(data) - len(tail))
                os.fsync(stream.fileno())
            events.append("trim-B")
        retry = "none"
        if "ack-B" not in events:
            events.append("retry-B")
            if b"B" in frames:
                retry = "dedup"
                events.append("dedup-B")
            else:
                retry = "append"
                append(b"B\n", "sync-B")
            events.append("ack-B")
        final = wal.read_text()
        return dict(token="bt1_2_s4_{seed}_{cut}_{power}".format(**draw),
                    recovered_mask=mask, observations=events, final_wal=final,
                    total=len(final.splitlines()), retry=retry)
