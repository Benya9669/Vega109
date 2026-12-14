#!/usr/bin/env python3
"""Stage a checksum-verified installer archive for Debian or Armbian."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile


def unpack(archive: Path, work: Path) -> Path:
    checksum = archive.with_suffix(".gz.sha256").read_text().split()
    if checksum != [hashlib.sha256(archive.read_bytes()).hexdigest(), archive.name]:
        raise ValueError("Invalid archive checksum")
    prefix = archive.name.removesuffix(".tar.gz")
    if not re.fullmatch(r"vega-\d+\.\d+\.\d+(?:-rc\d+)?", prefix):
        raise ValueError("Invalid release name")
    with tarfile.open(archive) as tar:
        seen = set()
        for item in tar:
            if (not item.isfile() or not item.name.startswith(prefix + "/") or
                    ".." in item.name.split("/") or item.name in seen):
                raise ValueError("Unexpected archive entry")
            seen.add(item.name)
        tar.extractall(work,filter="data")
    root = work / prefix
    manifest = set((root/"packaging/files.txt").read_text().splitlines())
    actual = {name.split("/",1)[1] for name in seen}
    if "packaging/vega-update.pub" in actual:
        if hashlib.sha256((root/"packaging/vega-update.pub").read_bytes()).hexdigest() != (root/"packaging/ota.sha256").read_text().split()[0]:
            raise ValueError("Wrong OTA key")
        actual.remove("packaging/vega-update.pub")
    if not manifest <= actual or len(actual-manifest) != 1 or not re.fullmatch(
            r"dist/vega-[a-zA-Z0-9.-]+\.apk", next(iter(actual-manifest))):
        raise ValueError("Wrong installer contents")
    return root


def deb(root: Path, out: Path) -> Path:
    version = root.name[5:].replace("-rc","~rc")
    # GitHub replaces ~ in asset names. Keep Debian's pre-release ordering in control.
    target = out / f"vega-installer_{version.replace('~', '.')}_arm64.deb"
    if target.exists():
        raise FileExistsError(target)
    stage = root.parent/"package"
    (stage/"DEBIAN").mkdir(parents=True)
    (stage/"usr/bin").mkdir(parents=True)
    shutil.copytree(root,stage/"usr/lib/vega-installer")
    wrapper = stage/"usr/bin/vega-install"
    wrapper.write_text('#!/bin/sh\nexec /usr/lib/vega-installer/install.sh "$@"\n')
    wrapper.chmod(0o755)
    (stage/"DEBIAN/control").write_text(f"""Package: vega-installer
Version: {version}
Architecture: arm64
Section: sound
Priority: optional
Maintainer: Vega <vega@localhost>
Depends: bash, systemd, dbus-user-session, iproute2, python3 (>= 3.11), python3-aiohttp, python3-cryptography, python3-requests, python3-socks, python3-typing-extensions, python3-mutagen, mpv, ffmpeg, pipewire, pipewire-pulse, wireplumber, rtkit, python3-pil, tap-plugins, pulseaudio-utils, alsa-utils, ca-certificates, curl, openssl
Suggests: binutils, python3-dbus, libspa-0.2-bluetooth, bluez, bluez-tools, bluez-obexd, acl, cifs-utils, avahi-daemon, shairport-sync, gmediarender, gstreamer1.0-pulseaudio, gstreamer1.0-plugins-good, gstreamer1.0-libav, python3-libgpiod, gpiod, python3-evdev, python3-paho-mqtt
Description: Vega headless audio player installer for Armbian
 Run sudo vega-install explicitly to configure the player.
""")
    # Normalize directory modes under restrictive umasks.
    for p in stage.rglob("*"):
        if p.is_dir():
            p.chmod(0o755)
    subprocess.run(["dpkg-deb","--root-owner-group","--build",stage,target],check=True,
                   env={**os.environ, "SOURCE_DATE_EPOCH":"1704067200"})
    subprocess.run(["dpkg-deb","--info",target],check=True,stdout=subprocess.DEVNULL)
    return target


def overlay(root: Path, out: Path) -> Path:
    target = out / (root.name + "-userpatches.tar")
    with tarfile.open(target,"x") as tar:
        paths = [(root/"packaging/armbian/customize-image.sh","userpatches/customize-image.sh")]
        paths.extend((p,"userpatches/overlay/OrangePlay/"+p.relative_to(root).as_posix())
                     for p in sorted(root.rglob("*")) if p.is_file())
        for path,name in paths:
            info = tar.gettarinfo(str(path),arcname=name)
            info.mtime = info.uid = info.gid = 0
            info.uname = info.gname = "root"
            with path.open("rb") as stream:
                tar.addfile(info,stream)
    return target


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    parser.add_argument("--out",type=Path,default=Path("dist"))
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = unpack(args.archive,Path(tmp))
        for build in (deb,overlay):
            file = build(root,args.out)
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            file.with_name(file.name+".sha256").write_text(f"{digest}  {file.name}\n")
            print(file.name,digest)


if __name__ == "__main__":
    main()
