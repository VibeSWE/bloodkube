"""Cut only our own guest at readiness, then cold boot its ext4 disk."""
import os
import subprocess
import sys

base = sys.argv[1:]
device = "virtio-blk-device" if "ttyAMA0" in base[-1] else "virtio-blk-pci"
disk = ["-drive", "file=disk.raw,format=raw,if=none,id=test,cache=none",
        "-device", device + ",drive=test"]
env = dict(os.environ, LD_LIBRARY_PATH=os.getenv("QEMU_LIB", ""))
for boot in (0, 1):
    cmd = base[:-1] + [base[-1] + f" recovery={boot}"] + disk
    seen = set()
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, env=env) as vm:
        try:
            for raw in vm.stdout:
                line = raw.decode(errors="replace").strip()
                if boot == 0 and line == "ready gamma":
                    vm.kill()
                    print("POWER_CUT", flush=True)
                    break
                print(line, flush=True)
                seen.update(line.split()[:1])
            status = vm.wait(timeout=5)
            if boot == 0:
                assert status == -9 and {"TLS_PASS", "SERVICE_RESTART_PASS"} <= seen
            else:
                assert status == 0 and {"POWER_RECOVERY_PASS", "S1_IDENTITY_PASS", "S2_VM_PASS"} <= seen
        finally:
            if vm.poll() is None:
                vm.kill()
