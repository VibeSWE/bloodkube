"""Cold-boot S4 cuts against an ext4 disk in an isolated Apple VZ guest."""
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

import crash_replay as replay

HERE = Path(__file__).resolve().parent
KERNEL = Path("/Applications/OrbStack.app/Contents/Resources/assets/release/arm64/kernel")


def boot(work, disk, mode):
    cmd = [work / "vz", KERNEL, work / "root.raw", disk, mode]
    barrier = b"S4-DONE" if mode in ("pending", "answered") else b"!"
    output = bytearray()
    deadline = monotonic() + 15
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as vm:
        try:
            while barrier not in output:
                if not select.select([vm.stdout], [], [], max(0, deadline-monotonic()))[0]:
                    raise TimeoutError(output.decode(errors="replace"))
                chunk = os.read(vm.stdout.fileno(), 4096)
                output.extend(chunk)
                if not chunk or b"S4-FAILED" in output or b"Kernel panic" in output:
                    raise RuntimeError(output.decode(errors="replace"))
            tail, _ = vm.communicate(b"cut\n", timeout=10)
            output.extend(tail)
            if vm.returncode or b"VZ-STOPPED" not in output:
                raise RuntimeError(output.decode(errors="replace"))
        finally:
            if vm.returncode is None:
                vm.kill()
                vm.wait(timeout=5)
    return output.decode().replace("\r", "")


def fields(output):
    return dict(line.split(" ", 1) for line in output.splitlines()
                if line.startswith(("BEFORE ", "BATCH ", "RECOVERED ", "REPLY ", "FINAL ")))


def dirty(disk):
    # ext4 s_feature_incompat: RECOVER is set while the journal needs replay.
    with disk.open("rb") as f:
        f.seek(1024 + 56)
        assert f.read(2) == b"\x53\xef"
        f.seek(1024 + 96)
        return bool(int.from_bytes(f.read(4), "little") & 4)


def trial(work, case, index, boots, launch, arch):
    disk = work / f'{case["seed"]}-{index}.raw'
    shutil.copyfile(work / "blank.raw", disk)
    assert not dirty(disk)
    ids = []

    def cold(mode):
        out = launch(work, disk, mode)
        match = re.search(r"S4-BOOT (\S+) " + arch + r" 65534 ([0-9a-f-]{36})", out)
        assert match and match[2] not in boots and dirty(disk), out
        boots.add(match[2])
        ids.append(match[2])
        return out

    first = cold(str(case["decisions"][0]))
    signal = re.search(r"S4-CUT ([aAbBt]+)!", first)[1]
    markers = dict(a="sync-A", A="ack-A", b="sync-B", B="ack-B", t="sync-fragment")
    events = [markers[c] for c in signal]
    if "b" in signal and "B" not in signal:
        events.append("drop-B")
    events.append("crash")
    data = fields(cold("answered" if "B" in signal else "pending"))
    result = replay.validate(case, events, bytes.fromhex(data["BEFORE"]), json.loads(data["BATCH"]),
                             bytes.fromhex(data["RECOVERED"]), json.loads(data.get("REPLY", "null")),
                             bytes.fromhex(data["FINAL"]))
    # The recovery VM was also stopped without shutdown. Prove the retry
    # survived and a subsequent answered restart changes no bytes.
    check = fields(cold("answered"))
    assert "REPLY" not in check
    assert check["BEFORE"] == check["RECOVERED"] == check["FINAL"] == data["FINAL"]
    batch = json.loads(check["BATCH"])
    assert batch["code"] == 200 and batch["retry"] == "none"
    assert [e["item"]["value"] for e in batch["events"]] == ["1", "2"]
    print(f'{case["token"]} run={index} barrier={signal}! boots={",".join(ids)}', flush=True)
    return result


def main():
    if not __debug__:
        raise RuntimeError("run without -O")
    kernel_hash = hashlib.sha256(KERNEL.read_bytes()).hexdigest()
    if kernel_hash != "9aab8ad024a74f18d0eb74bdda1a2de789af12615c72f492e17b00f271373e41":
        raise RuntimeError(f"unverified kernel revision {kernel_hash}")
    print("kernel sha256", kernel_hash, flush=True)
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        subprocess.run(["bash", HERE / "vm/build.sh", work], check=True)
        print("worker sha256", hashlib.sha256((work / "arm64/worker").read_bytes()).hexdigest())
        run_suite(work, boot, "aarch64")


def run_suite(work, launch, arch):
    if not __debug__:
        raise RuntimeError("run without -O")
    oracle = json.loads((HERE / "s4.json").read_text())
    golden = json.loads((HERE / "golden/trace.json").read_text())["results"]
    assert len(oracle["cases"]) == len(golden) == 3
    assert {case["decisions"][0] for case in oracle["cases"]} == {0, 1, 2}
    boots = set()
    for case, expected in zip(oracle["cases"], golden):
        first, second = [trial(work, case, n, boots, launch, arch) for n in (1, 2)]
        assert first == second and first[0] == expected
        result, before, recovered, final = first
        assert result["final_wal"] == oracle["final_wal"]
        print(f'mask={result["recovered_mask"]} retry={result["retry"]} '
              f'bytes={len(before)}/{len(recovered)}/{len(final)} events={len(result["observations"])}')
    assert len(boots) == 18
    print("PASS: 6 independent ext4 disks, 18 distinct cold boots and forced stops, all traces matched")


if __name__ == "__main__":
    main()
