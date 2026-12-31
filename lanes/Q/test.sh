#!/bin/sh
set -eu
export PYTHONOPTIMIZE=0
cd "$(dirname "$0")/../.."
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
python3 -B -m unittest discover -s lanes/Q -v
lanes/Q/run.sh --report "$scratch/pass.json"
for fault in omit-endpoint suppress-faults; do
    if lanes/Q/run.sh "--$fault" --report "$scratch/$fault.json" 2>"$scratch/error"; then
        echo "unexpected pass for $fault" >&2
        exit 1
    fi
    if ! test -s "$scratch/$fault.json"; then
        cat "$scratch/error" >&2
        exit 1
    fi
done
python3 - "$scratch" <<'PY'
import json
from pathlib import Path
import sys
def load(name):
    return json.loads((Path(sys.argv[1]) / (name + ".json")).read_text())
good = load("pass")
missing = load("omit-endpoint")["failure"]
assert missing == good["missing_endpoint_control"]
assert missing["seed"] == 0 and missing["first_divergence"] == 0
assert missing["observed"][0]["value"] == ""
silent = load("suppress-faults")["failure"]
assert silent["reason"] == "unfired required faults: lost-reply, torn-tail"
assert all(not r["coverage"] for r in silent["trace"])
print("confirmed missing endpoint and silent sweep failures")
PY
