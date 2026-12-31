"""Build a fixed OCI layout and resolve its sole regular file at build time."""
import hashlib
import io
import json
from pathlib import Path
import platform
import subprocess
import tarfile
import argparse


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def archive(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.mode = 0o755 if name == "probe" else 0o644
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
    return out.getvalue()


layout = {"oci-layout": encode({"imageLayoutVersion": "1.0.0"})}


def blob(kind, data):
    digest = hashlib.sha256(data).hexdigest()
    layout["blobs/sha256/" + digest] = data
    return {"digest": "sha256:" + digest, "size": len(data),
            "mediaType": "application/vnd.oci.image." + kind}


arch, machine = {"aarch64": ("arm64", 183), "x86_64": ("amd64", 62)}[platform.machine()]
parser = argparse.ArgumentParser()
parser.add_argument("--prebuilt", action="store_true", help="pack a supplied native ./probe ELF")
if not parser.parse_args().prebuilt:
    subprocess.run(["cc", "-nostdlib", "-static", "-no-pie", "-s",
                "-Wl,--build-id=none,-z,noexecstack", "probe.S", "-o", "probe"], check=True)
elf = Path("probe").read_bytes()
assert elf[:6] == b"\x7fELF\x02\x01" and int.from_bytes(elf[18:20], "little") == machine
layer = blob("layer.v1.tar", archive({"probe": elf}))
target = {"os": "linux", "architecture": arch}
config = blob("config.v1+json", encode({
    **target, "config": {"Entrypoint": ["/probe"]},
    "rootfs": {"type": "layers", "diff_ids": [layer["digest"]]}}))
manifest = blob("manifest.v1+json", encode({
    "schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
    "config": config, "layers": [layer]}))
layout["index.json"] = encode({"schemaVersion": 2, "manifests": [{**manifest, "platform": target}]})
image = archive(layout)
Path("image.tar").write_bytes(image)
with tarfile.open("image.tar") as tar:
    desc = json.load(tar.extractfile("index.json"))["manifests"][0]

    def resolve(d):
        member = tar.getmember("blobs/" + d["digest"].replace(":", "/"))
        data = tar.extractfile(member).read()
        assert len(data) == d["size"] and "sha256:" + hashlib.sha256(data).hexdigest() == d["digest"]
        return member.offset_data, data

    spec = json.loads(resolve(desc)[1])
    cfg = json.loads(resolve(spec["config"])[1])
    offset, data = resolve(spec["layers"][0])
    assert cfg["architecture"] == arch and cfg["rootfs"]["diff_ids"] == [layer["digest"]]
    with tarfile.open(fileobj=io.BytesIO(data)) as root:
        entry, = root.getmembers()
        assert entry.isfile() and "/" + entry.name == cfg["config"]["Entrypoint"][0]
        offset += entry.offset_data
        assert image[offset:offset + entry.size] == elf
Path("image.h").write_text(
    f'#define OFFSET {offset}\n#define LENGTH {len(elf)}\n'
    f'#define DIGEST "{desc["digest"]}"\n'
    'static const unsigned char image[] = {\n' +
    "".join(",".join(map(str, image[i:i+32])) + ",\n" for i in range(0, len(image), 32)) + '};\n')
print("linux/" + arch, desc["digest"], "layout", hashlib.sha256(image).hexdigest())
