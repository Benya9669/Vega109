#!/usr/bin/env python3
"""Build the Vega distribution from the reviewed manifest, without local state."""
import argparse
import re
import gzip
import hashlib
import io
from pathlib import Path
import tarfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def build(destination: Path, apk: Path, update_key: Path | None = None, *, with_yandex: bool = False) -> None:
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
        if path.suffix not in {".tgz", ".png", ".apk", ".ttf", ".whl"}:
            data = data.replace(b"\r\n", b"\n")
        expected[prefix + "/" + name] = data
    if with_yandex:
        # Keep the original, unmodified LGPL wheel (including its license) replaceable.
        wheel = "backend/vega/yandex_music-3.2.3-py3-none-any.whl"
        url = "https://files.pythonhosted.org/packages/74/be/b25c5d5cf1431f1178388b92b830a3081b8cf18b7a4e0a3766ae110e1dc0/" + Path(wheel).name
        with urlopen(url, timeout=45) as response:
            payload = response.read(4 * 1024 * 1024)
        if hashlib.sha256(payload).hexdigest() != "37192752218fbab98575990ce2b108f86afa8ea3fa33bb29a60e7e7b4f8eb2f0":
            raise ValueError("Invalid yandex-music dependency")
        expected[prefix + "/" + wheel] = payload
        manifest = prefix + "/packaging/files.txt"
        expected[manifest] = expected[manifest].rstrip(b"\n") + b"\n" + wheel.encode() + b"\n"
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
    parser.add_argument("--with-yandex",action="store_true")
    args = parser.parse_args()
    build(args.out,args.apk,args.update_key,with_yandex=args.with_yandex)
