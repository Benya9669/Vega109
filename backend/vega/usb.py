"""Read a dedicated systemd-managed, read-only volume. No mount privileges here."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import re
import stat

from .smb import MountedFiles, SmbError


MOUNT = Path("/mnt/vegausb")
UNIT = Path("/etc/systemd/system/mnt-vegausb.mount")
MARKER = "# Managed by vega-usb"
UUID = re.compile(r"[a-fA-F0-9]{2,16}(?:-[a-fA-F0-9]{2,12}){0,4}")
OPTIONS = {"ro", "nodev", "nosuid", "noexec", "nosymfollow"}


def mount_id(lines: list[str], device: str) -> str:
    """Reject other volumes, nested/stacked mounts, bind subdirectories and unsafe options."""
    found = ""
    for line in lines:
        fields = line.split()
        if len(fields) < 10:
            continue
        if fields[4].startswith(str(MOUNT) + "/"):
            return ""
        if fields[4] != str(MOUNT):
            continue
        if (found or fields[2] != device or fields[3] != "/" or
                not OPTIONS.issubset(fields[5].split(","))):
            return ""
        found = fields[0]
    return found


def detect() -> tuple[str, str]:
    try:
        lines = UNIT.read_text("utf8").splitlines()
        if lines[:1] != [MARKER]:
            return "", ""
        uuid = next((line.removeprefix("What=/dev/disk/by-uuid/") for line in lines if line.startswith("What=/dev/disk/by-uuid/")), "")
        if not UUID.fullmatch(uuid):
            return "", ""
    except (OSError, UnicodeError):
        return "", ""
    key = hashlib.sha256(uuid.encode()).hexdigest()[:20]
    try:
        info = (Path("/dev/disk/by-uuid") / uuid).stat()
        if stat.S_ISBLK(info.st_mode):
            dev = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
            lines = Path("/proc/self/mountinfo").read_text("utf8", errors="replace").splitlines()
            return key, mount_id(lines, dev)
    except OSError:
        pass
    return key, ""


class Volume(MountedFiles):
    source = "usb"

    def __init__(self, identity: tuple[str, str]):
        self.identity = identity
        self.settings = {"url": identity[0]}
        self.prefix = f"usb:{identity[0]}:"
        self._init_files()

    async def file_uri(self, track_id: str, *, track=None) -> str:
        if not track_id.startswith(self.prefix):
            raise SmbError("Трек с другого USB-накопителя")
        return await super().file_uri(track_id, track=track)

    def root(self) -> Path:
        return MOUNT

    def _require_online(self) -> Path:
        if not self.identity[1] or detect() != self.identity:
            raise SmbError("Подключите выбранный USB-накопитель")
        return MOUNT

    @staticmethod
    def _visible(name: str) -> bool:
        return MountedFiles._visible(name) and "\\" not in name and name.isprintable()

    def _resolve(self, relative: str) -> Path:
        path = self._require_online()
        if relative:
            for name in relative.split("/"):
                if not self._visible(name):
                    raise SmbError("Недопустимый путь на USB")
                path = path / name
                if path.is_symlink():
                    raise SmbError("Ссылки на USB не поддерживаются")
        return path


class UsbLibrary:
    def __init__(self):
        self.volume = Volume(("", ""))
        self.lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.volume.identity[0])

    async def refresh(self) -> bool:
        async with self._refresh_lock:
            identity = await asyncio.to_thread(detect)
            if self.volume.identity == identity:
                return False
            self.volume = Volume(identity)
            return True

    def snapshot(self) -> dict:
        mounted = bool(self.volume.identity[1])
        return {"configured":self.configured, "mounted":mounted,
                "status":"online" if mounted else "offline" if self.configured else "unconfigured",
                "revision":":".join(self.volume.identity)}

    async def _read(self, operation, *args, **kwargs):
        async with self.lock:
            volume = self.volume
            try:
                await asyncio.to_thread(volume._require_online)
                result = await getattr(volume, operation)(*args, **kwargs)
                await asyncio.to_thread(volume._require_online)
                return result
            except (OSError, ValueError, RecursionError) as exc:
                raise SmbError("Не удалось прочитать USB-накопитель") from exc

    async def file_uri(self, track_id: str, *, track=None) -> str:
        return await self._read("file_uri", track_id, track=track)

    async def lyrics(self, track_id: str) -> list[dict]:
        return await self._read("lyrics", track_id)

    async def browse(self, path: str) -> dict:
        return await self._read("browse", path)

    async def all_tracks(self, offset: int, limit: int) -> list:
        return await self._read("all_tracks", offset, limit)

    async def cover(self, key: str, size: int) -> bytes:
        return await self._read("cover", key, size)
