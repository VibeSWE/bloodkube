"""Check both native manifests and compare all four S4 observation streams."""
import json
import re
import sys
from pathlib import Path

if not __debug__:
    raise RuntimeError("assertions required")
if len(sys.argv) != 3:
    raise SystemExit("usage: python3 g0/compare.py ARM64_LOG AMD64_LOG")
traces = Path(__file__).resolve().parents[1] / "investigations/s4/traces.json"
cases = json.loads(traces.read_text())["cases"]
expect = [" ".join(map(str, [row["seed"], *row["decisions"], row["recovered_mask"],
                            ",".join(row["observations"]), row["token"]])) for row in cases]
for machine, arch, name in zip(("aarch64", "x86_64"), ("arm64", "amd64"), sys.argv[1:]):
    data = Path(name).read_text()
    assert data.splitlines()[0].endswith(" " + machine)
    assert "executed=10 passed=10 failed=0 skipped=0 refused=0" in data
    assert "four source digests and selected fields match" in data
    assert "two byte-identical runs, eight pairs, three S4 cases, two OCI descriptors" in data
    assert data.count("executed=5 passed=5 failed=0 skipped=0 refused=0") == 2
    assert "executed=2 passed=2 failed=0 skipped=0 refused=0" in data
    assert [line for line in data.splitlines() if " bt1_2_s4_" in line] == expect * 2
    images = re.findall("^linux/" + arch + r" (sha256:[0-9a-f]{64}) layout ([0-9a-f]{64})$", data, re.M)
    assert len(images) == 2 and images[0] == images[1]
    assert not re.search(r"NEEDED.*lib(ssl|crypto)", data)
    sections = data.split("native offline --opt ")
    assert len(sections) == 3
    for opt, log in zip((2, 3), sections[1:]):
        flags = f"verified -O{opt} -fno-vectorize -fno-slp-vectorize"
        assert "S4 " + flags in sections[0] and log.startswith(str(opt) + "\n") and flags in log
        assert re.search(r"^[0-9a-f]{64}  host$", log, re.M)
        for check in ("PASS second process denied", "PASS no sandbox launch", "pids.current=1 pids.max=1",
                      images[0][0], "ABC/37", "trusted TLSv1.3", "PASS mTLS and four rejection cases",
                      "PASS empty leaf after exit"):
            assert check in log, (arch, opt, check)
    print(f"PASS {arch} O2/O3 host, PID limit, embedded probe, mTLS and contracts")
print("PASS exact S4 traces match across both CPUs and optimization levels")
