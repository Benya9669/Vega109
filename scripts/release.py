#!/usr/bin/env python3
"""Build the Vega distribution from the reviewed manifest, without local state."""
import argparse
import re
import gzip
import hashlib
import io
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]


def build(destination: Path, apk: Path, update_key: Path | None = None) -> None:
    version = re.search(r'__version__ = "([0-9.]+(?:-rc[0-9]+)?)"', (ROOT / "backend/vega/__init__.py").read_text("utf8"))
    prefix = "vega-" + version[1]
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / (prefix + ".tar.gz")
    inputs = (ROOT / "packaging/files.txt").read_text("utf8").splitlines()
    files = {name: ROOT / name for name in inputs}
    files["dist/" + apk.name] = apk
    if len(files) != len(inputs)+1 or apk.suffix != ".apk":
        raise ValueError("Check file list and APK")
    if update_key:
        pin = (ROOT / "packaging/ota.sha256").read_text().split()[0]
        if hashlib.sha256(update_key.read_bytes()).hexdigest() != pin:
            raise ValueError("Wrong OTA verification key")
        files["packaging/vega-update.pub"] = update_key
    expected = {}
    for name, path in sorted(files.items()):
        if path.is_symlink() or ".." in Path(name).parts or Path(name).is_absolute() or path.suffix in {
                ".jks", ".env", ".key", ".p12", ".pem", ".sqlite", ".pyc"}:
            raise ValueError(name)
        data = path.read_bytes()
        if path.suffix not in {".tgz", ".png", ".apk", ".ttf"}:
            data = data.replace(b"\r\n", b"\n")
        expected[prefix + "/" + name] = data
    if update_key and apk.name == "vega-109-android.apk":
        expected[prefix + "/backend/vega/remote.apk"] = expected[prefix + "/dist/" + apk.name]
        manifest = prefix + "/packaging/files.txt"
        expected[manifest] = expected[manifest].rstrip(b"\n") + b"\nbackend/vega/remote.apk\n"
    with target.open("xb") as stream, gzip.GzipFile(fileobj=stream,mode="wb",mtime=0) as gz:
        with tarfile.open(fileobj=gz,mode="w") as tar:
            for name,data in expected.items():
                entry = tarfile.TarInfo(name)
                # HTTP file validators must change even for equal-length assets.
                entry.mtime = 1704067200 + int(hashlib.sha256(data).hexdigest()[:6], 16)
                entry.size = len(data)
                entry.mode = 0o755 if data.startswith(b"#!") else 0o644
                tar.addfile(entry,io.BytesIO(data))
    with tarfile.open(target) as tar:
        if tar.getnames() != list(expected) or any(tar.extractfile(n).read() != d for n,d in expected.items()):
            raise ValueError("Archive verification failed")
    checksum = hashlib.sha256(target.read_bytes()).hexdigest() + "  " + target.name + "\n"
    target.with_suffix(".gz.sha256").write_bytes(checksum.encode())
    print(len(expected), "verified files",checksum.strip())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out",type=Path,default=ROOT / "dist")
    parser.add_argument("--apk",type=Path,required=True)
    parser.add_argument("--update-key", type=Path)
    args = parser.parse_args()
    build(args.out,args.apk,args.update_key)
