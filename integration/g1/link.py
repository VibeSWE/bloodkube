"""A point-to-point TAP owned by the client and QEMU in a private netns."""
import errno
import json
import os
import socket
import subprocess as sp
import sys
import threading

from fixtures import PODS
from guest_workload import Workload

ADDRESS = "192.0.2.2"
PORT = 6443
LINK = f"test-link {ADDRESS}:{PORT}"
NETWORK = "isolated TAP 192.0.2.1/30"
PROBE = "sandbox preflight "


def isolate():
    # No host network mutation, even if invoked from a privileged shell.
    mark = "--private-client"
    if sys.argv[1:2] != [mark]:
        os.execvp("unshare", ["unshare", "-Urn", sys.executable, "-B", sys.argv[0],
                               mark, os.readlink("/proc/self/ns/net"), *sys.argv[1:]])
    if os.readlink("/proc/self/ns/net") == sys.argv[2] or socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError("expected a new empty network namespace")
    del sys.argv[1:3]


def tap():
    for args in ("link set lo up", "tuntap add dev g1 mode tap",
                 "addr add 192.0.2.1/30 dev g1", "link set g1 up"):
        sp.run(["ip", *args.split()], check=True)
    if ({name for _, name in socket.if_nameindex()} != {"lo", "g1"}
            or sp.check_output(["ip", "route", "show", "default"])):
        raise RuntimeError("unexpected client network")


def stock(work):
    def kubectl(*args, cert=True, body=None, watch=False):
        cmd = ["kubectl", "--kubeconfig=/dev/null", "--request-timeout=5s",
               f"--server=https://{ADDRESS}:{PORT}", "--tls-server-name=red.bk.test",
               f"--certificate-authority={work}/ca.pem", f"--cache-dir={work}/cache"]
        if cert:
            cmd.extend([f"--client-certificate={work}/admin.pem", f"--client-key={work}/admin.key"])
        else:
            # Force a request instead of kubectl prompting for a username.
            cmd.append("--token=missing-client-cert")
        # Each probe launches a short-lived Go client. Keep it bounded even
        # when the host exposes many CPUs to this single-vCPU fixture.
        opts = dict(env=dict(PATH=os.environ["PATH"], HOME=str(work), GOMAXPROCS="2"),
                    cwd=work, text=True)
        if watch:
            return sp.Popen([*cmd, *args], stdout=sp.PIPE, stderr=sp.PIPE, **opts)
        return sp.run([*cmd, *args], input=body, capture_output=True, timeout=12, **opts)
    return kubectl


def client(work, event):
    if event != LINK:
        with socket.socket() as sock:
            sock.settimeout(3)
            code = sock.connect_ex((ADDRESS, PORT))
            if code != errno.ECONNREFUSED:
                raise RuntimeError(f"{event} expected connection refused, got {code}")
        return "client connection refused"

    kubectl = stock(work)
    denied = kubectl("get", "--raw", PODS, cert=False)
    if not denied.returncode or denied.stdout or "tls: certificate required" not in denied.stderr:
        raise RuntimeError(f"expected client certificate rejection, got {denied!r}")
    typed = kubectl("get", "pods", "-n", "ns", "-o", "json")
    raw = kubectl("get", "--raw", PODS)
    for proc, kind in ((typed, "List"), (raw, "PodList")):
        if proc.returncode:
            raise RuntimeError("stock kubectl: " + proc.stderr)
        doc = json.loads(proc.stdout)
        if doc.get("kind") != kind or doc.get("items") != []:
            raise ValueError("unexpected initial Pod list")
    if json.loads(raw.stdout)["metadata"]["resourceVersion"] != "0":
        raise ValueError("nonempty API history")
    return "client mTLS required, stock kubectl discovered pods and read revision 0"


def observe(work, cmd, entry, cut=None):
    events = entry["events"] = []
    log = []
    workload = Workload(stock(work))
    with sp.Popen(cmd, cwd=work, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.STDOUT,
                  text=True, errors="replace") as vm:
        if cut is not None:
            cut.vm = vm
        timer = threading.Timer(60, vm.kill)
        timer.start()
        try:
            for line in vm.stdout:
                line = line.rstrip()
                log.append(line)
                if line.startswith("NET "):
                    entry.setdefault("attempts", []).append(line)
                if line.startswith(("CLI ", "OUT ")):
                    entry.setdefault("transcript", []).append(line)
                if line.startswith((PROBE, "peer ")):
                    events.append(line)
                elif line.startswith("G1 "):
                    event = line[3:]
                    events.append(event)
                    if event in ("local-only", LINK, "link-closed"):
                        events.append(client(work, event))
                        vm.stdin.write("ok\n")
                        vm.stdin.flush()
                    elif event in ("deploy", "api-restarted", "worker-restarted", "replace", "cleanup"):
                        events.append(workload.step(event))
                        vm.stdin.write("ok\n")
                        vm.stdin.flush()
            entry["exit"] = vm.wait()
        except BaseException:
            vm.kill()
            entry["serial_tail"] = log[-40:]
            raise
        finally:
            timer.cancel()
    return log
