"""Re-extract only the reviewed JSON-name / protobuf-number projection."""
import hashlib
import json
from pathlib import Path
import sys

REV = "77df699cc8fa13cb435c035fc19dd1678015bed1"
IR = Path("apigen/ir/v1.37.3")
DEFAULT = Path.home() / ".local/share/bloodkube/inputs" / REV / IR
PIN = Path(__file__).with_name("schema.json")


def extract(directory):
    pin = json.loads(PIN.read_text())
    assert pin["revision"] == REV and pin["path"] == str(IR)
    for name, spec in pin["files"].items():
        raw = (directory / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != spec["sha256"]:
            raise ValueError(f"{name}: unexpected source digest")
        messages = {m["name"]: m["fields"] for m in json.loads(raw)["messages"]}
        for message, selected in spec["messages"].items():
            tags = {f["json"]: f["tag"] for f in messages[message] if f.get("json") in selected}
            if tags != selected:
                raise ValueError(f"{name}: {message} field mismatch {tags}")
            spec["messages"][message] = tags
    return pin


if __name__ == "__main__":
    print(json.dumps(extract(Path(sys.argv[1]) if sys.argv[1:] else DEFAULT), indent=2, sort_keys=True))
