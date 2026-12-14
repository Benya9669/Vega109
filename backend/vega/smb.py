from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from . import sidecar
from .model import Track, positive_int
from .smb_proto import normalize_version
from .state import atomic_write, redact

log = logging.getLogger("vega.smb")

AUDIO_EXTENSIONS = {
    ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav",
    ".aiff", ".aif", ".alac", ".dsf", ".dff", ".wv", ".ape",
}
COVER_NAMES = tuple(f"{name}.{ext}" for name in ("cover", "folder", "front") for ext in ("jpg","jpeg","png"))
CONTENT_TYPES = {
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
    ".alac": "audio/mp4",
    ".dsf": "audio/dsf",
    ".dff": "audio/dff",
}
SKIP_DIRS = {
    "@eaDir", "#recycle", "$RECYCLE.BIN", "System Volume Information",
    ".thumbnails", ".Trash", ".Trashes", "lost+found",
}


class SmbError(RuntimeError):
    pass


def normalize_smb_url(raw: str) -> dict:
    raw = (raw or "").strip()
    if not raw:
        raise SmbError("Укажите SMB-ссылку")
    raw = raw.replace("\\", "/")
    if raw.startswith("//"):
        raw = "smb:" + raw
    if "://" not in raw:
        raw = "smb://" + raw.lstrip("/")
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("smb", "cifs"):
        raise SmbError("Ссылка должна начинаться с smb://")
    server = parts.netloc.strip()
    if not server or "/" in server:
        raise SmbError("В SMB-ссылке не указан сервер")
    segments = [segment for segment in parts.path.split("/") if segment]
    if not segments:
        raise SmbError("В SMB-ссылке не указана общая папка (share)")
    share = segments[0]
    subpath = "/".join(segments[1:])
    if ".." in subpath.split("/"):
        raise SmbError("Недопустимый путь SMB")
    normalized = f"smb://{server}/{share}"
    if subpath:
        normalized += "/" + subpath
    return {
        "url": normalized,
        "server": server,
        "share": share,
        "subpath": subpath,
    }


def _first_tag(tags, key: str) -> str:
    try:
        value = tags.get(key)
        if isinstance(value, (list, tuple)) and value:
            return str(value[0]).strip()
        if value is not None:
            return str(value).strip()
    except Exception:
        pass
    return ""


def _number_tag(value: str) -> Optional[int]:
    try:
        return int(str(value).split("/")[0])
    except (TypeError, ValueError):
        return None


class _SmbMount:
    def __init__(
        self,
        state,
        *,
        enabled: bool = True,
        mount_path: str = "/mnt/vega-smb",
        status_path: str = "/run/vega-smb/status.json",
        cache_dir: Optional[str] = None,
    ):
        self.state = state
        self.enabled = enabled
        self.mount_path = Path(mount_path)
        self.status_path = Path(status_path)
        self.request_path = Path(state.dir) / "smb_mount.json"
        self.cache_dir = Path(cache_dir) if cache_dir else Path(state.dir) / "smb-cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._init_files()
        self._status = {"state": "unconfigured", "mounted": False, "error": ""}
        self._status_task: asyncio.Task | None = None
        self._notify = None
        self._last_sig = ""

    @property
    def settings(self) -> dict:
        return self.state.settings.setdefault("smb", {})

    @property
    def configured(self) -> bool:
        return self.enabled and bool(str(self.settings.get("url") or "").strip())

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise SmbError("Модуль SMB отключён в установщике Vega")

    def public_settings(self) -> dict:
        settings = self.settings
        key = str(settings.get("password") or "")
        status = self.status()
        return {
            "url": str(settings.get("url") or ""),
            "username": str(settings.get("username") or ""),
            "domain": str(settings.get("domain") or ""),
            "version": normalize_version(str(settings.get("version") or "")),
            "has_password": bool(key),
            "configured": self.configured,
            "enabled": self.enabled,
            "status": status.get("state", "unconfigured"),
            "mounted": bool(status.get("mounted")),
            "error": status.get("error", ""),
            "active_version": status.get("version", ""),
            "mountpoint": str(self.mount_path),
        }

    def _parse_config(self) -> dict:
        settings = self.settings
        raw = str(settings.get("url") or "")
        if not raw:
            return {}
        try:
            return normalize_smb_url(raw)
        except SmbError:
            return {}

    def _subpath(self) -> str:
        return self._parse_config().get("subpath", "")

    def root(self) -> Path:
        subpath = self._subpath()
        return self.mount_path / subpath if subpath else self.mount_path

    def status(self) -> dict:
        if not self.enabled:
            return {"state": "disabled", "mounted": False, "error": "Модуль SMB отключён в установщике Vega"}
        mounted = self.mount_path.is_mount()
        result = dict(self._status)
        if self.configured:
            if mounted:
                result.update({"state": "online", "mounted": True, "error": ""})
            else:
                if result.get("state") in ("unconfigured", "online", "mounting"):
                    result["state"] = "offline"
                result["mounted"] = False
        else:
            result.update({"state": "unconfigured", "mounted": mounted, "error": ""})
        return result

    def _write_request(self, enabled: bool) -> None:
        settings = self.settings
        config: dict = {"enabled": bool(enabled)}
        parsed = self._parse_config() if enabled else None
        if enabled:
            if not parsed:
                raise SmbError("SMB-ссылка не настроена")
            config.update(
                {
                    "server": parsed["server"],
                    "share": parsed["share"],
                    "subpath": parsed["subpath"],
                    "username": str(settings.get("username") or ""),
                    "password": str(settings.get("password") or ""),
                    "domain": str(settings.get("domain") or ""),
                    "version": normalize_version(str(settings.get("version") or "")),
                    "mountpoint": str(self.mount_path),
                }
            )
        atomic_write(
            self.request_path,
            json.dumps(config, ensure_ascii=False, separators=(",", ":")),
        )

    async def start(self, notify=None) -> None:
        self._notify = notify
        if self.configured and not self.mount_path.is_mount():
            try:
                self._write_request(True)
            except Exception as exc:
                log.warning("SMB request failed: %s", redact(exc))
        self._status_task = asyncio.create_task(self._status_loop(), name="smb-status")
        await self._refresh_status()

    async def stop(self) -> None:
        if self._status_task:
            self._status_task.cancel()
            try:
                await self._status_task
            except (asyncio.CancelledError, Exception):
                pass

    async def _status_loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            await self._refresh_status()

    async def _refresh_status(self) -> None:
        self._read_status_file()
        current = self.status()
        sig = json.dumps(current, sort_keys=True)
        if sig != self._last_sig:
            self._last_sig = sig
            if self._notify and self._last_sig:
                self._notify()

    def _read_status_file(self) -> None:
        try:
            payload = json.loads(self.status_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                self._status = {
                    "state": str(payload.get("state") or "offline"),
                    "mounted": bool(payload.get("mounted")),
                    "error": redact(payload.get("error") or ""),
                    "version": normalize_version(str(payload.get("version") or "")),
                }
        except (OSError, ValueError):
            if self.configured:
                self._status = {"state": "offline", "mounted": False, "error": ""}
            else:
                self._status = {"state": "unconfigured", "mounted": False, "error": ""}

    async def _wait_status(self, timeout: float = 110.0, after_ns: int = 0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                fresh = self.status_path.stat().st_mtime_ns >= after_ns
            except OSError:
                fresh = False
            if fresh:
                self._read_status_file()
                state = self.status()
                if state.get("state") in ("online", "error", "disabled"):
                    return state
            await asyncio.sleep(0.5)
        self._read_status_file()
        return self.status()

    async def configure(
        self,
        url: str,
        username: str,
        password: str,
        domain: str,
        version: str = "",
    ) -> dict:
        self._require_enabled()
        parsed = normalize_smb_url(url)
        settings = self.settings
        self._clear_index()
        settings["url"] = parsed["url"]
        settings["username"] = (username or "").strip()
        settings["domain"] = (domain or "").strip()
        settings["version"] = normalize_version(version)
        if password:
            settings["password"] = password
        elif not settings.get("password"):
            settings["password"] = ""
        self.state.touch()
        self._write_request(True)
        return await self._wait_status(after_ns=self.request_path.stat().st_mtime_ns)

    async def clear(self) -> dict:
        self._require_enabled()
        self._clear_index()
        self.settings["url"] = ""
        self.settings["password"] = ""
        self.settings["username"] = ""
        self.settings["domain"] = ""
        self.settings["version"] = ""
        self.state.touch()
        self._write_request(False)
        return await self._wait_status(8.0, after_ns=self.request_path.stat().st_mtime_ns)

    async def reconnect(self) -> dict:
        self._require_enabled()
        if not self.configured:
            raise SmbError("SMB не настроен")
        self._write_request(True)
        return await self._wait_status(after_ns=self.request_path.stat().st_mtime_ns)

    def _require_online(self) -> Path:
        self._require_enabled()
        if not self.configured:
            raise SmbError("SMB-библиотека не настроена")
        if not self.mount_path.is_mount():
            raise SmbError("SMB-шара не смонтирована — проверьте NAS и настройки")
        root = self.root()
        if not root.is_dir():
            raise SmbError("Каталог SMB-библиотеки не найден")
        return root


class MountedFiles:
    """Read-only catalogue shared by the NAS mount and a single removable volume."""

    source = "smb"
    prefix = "smb:"

    def _init_files(self) -> None:
        self._art: dict[str, tuple[str,str]] = {}
        self._art_limit = asyncio.Semaphore(2)
        self._meta_cache: dict[str, tuple[float, Track]] = {}
        self._all_cache: tuple[float, list[str | Track]] = (0.0, [])

    def _resolve(self, relative: str) -> Path:
        root = self._require_online()
        relative = (relative or "").replace("\\", "/").strip("/")
        if ".." in relative.split("/"):
            raise SmbError("Недопустимый путь")
        target = (root / relative).resolve() if relative else root.resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            raise SmbError("Путь вне SMB-библиотеки") from None
        return target

    @staticmethod
    def _visible(name: str) -> bool:
        return bool(name) and not name.startswith(".") and name not in SKIP_DIRS

    def _clear_index(self) -> None:
        self._meta_cache.clear()
        self._art.clear()
        self._all_cache = (0.0, [])

    def _cover_key(self, directory: str) -> str:
        value = f"{self.settings.get('url')}\n{directory}"
        return self.source + "-art-" + hashlib.sha256(value.encode()).hexdigest()

    def _index_art(self, directory: str, names) -> str | None:
        files = {name.casefold():name for name in names if name.casefold() in COVER_NAMES}
        key = self._cover_key(directory)
        for name in COVER_NAMES:
            if name in files:
                self._art[key] = (directory,files[name])
                return key
        self._art.pop(key,None)
        return None

    def _read_cover(self, key: str, size: int) -> bytes:
        from PIL import Image

        directory,name = self._art.get(key, ("",""))
        if not name or key != self._cover_key(directory):
            raise SmbError("Нет обложки")
        path = self._resolve(directory) / name
        if path.is_symlink() or not path.is_file():
            raise SmbError("Нет файла обложки")
        limit = 8*1024*1024
        with path.open("rb") as source:
            data = source.read(limit+1)
        if len(data)>limit:
            raise SmbError("Обложка крупнее 8 МиБ")
        with Image.open(io.BytesIO(data),formats=["JPEG","PNG"]) as image:
            if image.width * image.height > 8_000_000:
                raise SmbError("Обложка крупнее 8 Мп")
            image.thumbnail((size,size))
            result = io.BytesIO()
            image.convert("RGB").save(result,format="JPEG",quality=88)
            return result.getvalue()

    async def cover(self, key: str, size: int) -> bytes:
        from PIL import Image
        async with self._art_limit:
            try:
                return await asyncio.to_thread(self._read_cover,key,size)
            except (OSError,ValueError,Image.DecompressionBombError) as exc:
                raise SmbError("Не удалось прочитать обложку") from exc

    def _audio(self, path: Path) -> bool:
        return path.suffix.lower() in AUDIO_EXTENSIONS and path.is_file()

    def _metadata(self, path: Path, rel: str) -> Track:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0
        key = self._cover_key(rel.rpartition("/")[0])
        cached = self._meta_cache.get(rel)
        if cached and cached[0] == mtime:
            cached[1].cover_art = key if key in self._art else None
            return cached[1]
        title = path.stem
        suffix = path.suffix.lower()
        artist = path.parent.name if path.parent.name else ""
        album = path.parent.name if path.parent.name else ""
        duration = 0.0
        track_number = None
        disc_number = None
        year = None
        bit_depth = None
        sample_rate = None
        bitrate = None
        try:
            from mutagen import File as MutagenFile  # type: ignore

            audio = MutagenFile(str(path), easy=True)
            if audio is not None:
                tags = getattr(audio, "tags", None) or {}
                title = _first_tag(tags, "title") or title
                artist = _first_tag(tags, "artist") or artist
                album = _first_tag(tags, "album") or album
                track_number = _number_tag(_first_tag(tags, "tracknumber"))
                disc_number = _number_tag(_first_tag(tags, "discnumber"))
                year = _number_tag(_first_tag(tags, "date") or _first_tag(tags, "year"))
                info = getattr(audio, "info", None)
                if info is not None:
                    duration = float(getattr(info, "length", 0) or 0)
                    sample_rate = positive_int(getattr(info, "sample_rate", None))
                    # In compressed WAVE files the PCM width is not the encoded depth
                    # and Mutagen's calculated bitrate does not apply.
                    pcm_wave = suffix == ".wav" and getattr(info, "audio_format", None) in (1, 3)
                    if suffix != ".wav" or pcm_wave:
                        bits_per_second = positive_int(getattr(info, "bitrate", None))
                        if bits_per_second:
                            bitrate = (bits_per_second + 500) // 1000 or None
                    lossless_depth = suffix in (".flac", ".aiff", ".aif", ".wv") or getattr(info, "codec", None) == "alac"
                    if pcm_wave or lossless_depth:
                        bit_depth = positive_int(getattr(info, "bits_per_sample", None))
        except Exception:
            pass
        track = Track(
            id=self.prefix + rel.replace("\\", "/"),
            title=title,
            artist=artist,
            album=album,
            duration=duration,
            track_number=track_number,
            disc_number=disc_number,
            year=year,
            suffix=suffix.lstrip("."),
            content_type=CONTENT_TYPES.get(suffix, "audio/*"),
            source=self.source,
            cover_art=key if key in self._art else None,
            bitrate=bitrate,
            bit_depth=bit_depth,
            sample_rate=sample_rate,
        )
        self._meta_cache[rel] = (mtime, track)
        return track

    def _sheet(self, base: Path, folder: str, sheet: str,
               names: set[str]) -> list[tuple[Track, str, sidecar.CueTrack]]:
        if ":" in sheet or "\\" in sheet or not sheet.isprintable():
            raise ValueError("Invalid CUE filename")
        text = sidecar.read_text(base / sheet)
        parts = sidecar.parse_cue(text)
        tracks = {}
        for name in dict.fromkeys(part.file for part in parts):
            actual = name
            if name not in names:
                matches = [n for n in names if n.casefold() == name.casefold()]
                if len(matches) != 1:
                    raise ValueError("Ambiguous CUE filename")
                actual = matches[0]
            path = base / actual
            if not self._visible(actual) or path.is_symlink() or not self._audio(path):
                raise ValueError("Missing CUE audio")
            rel = f"{folder}/{actual}".lstrip("/")
            tracks[name] = self._metadata(path, rel)
        digest = hashlib.sha256(text.encode())
        for track in tracks.values():
            digest.update(b"\0" + track.id.encode())
        key = self.prefix + "@cue:" + digest.hexdigest()[:24]
        sheet_rel = f"{folder}/{sheet}".lstrip("/")
        rows = []
        for part in parts:
            original = tracks[part.file]
            if original.duration and (part.start >= original.duration or part.end > original.duration):
                raise ValueError("INDEX beyond audio duration")
            duration = (part.end or original.duration) - part.start
            row = replace(original, id=f"{key}:{part.number:02d}:{sheet_rel}",
                          title=part.title or f"{original.title} · {part.number:02d}",
                          track_number=part.number, artist=part.artist or original.artist,
                          album=part.album or original.album, duration=max(0, duration))
            rows.append((row, original.id.removeprefix(self.prefix), part))
        return rows

    def _catalog(self, base: Path, folder: str, names: list[str]) -> list[str | Track]:
        """Keep ordinary audio lazy. Replace a complete image only once."""
        sheets = sorted((n for n in names if n.lower().endswith(".cue")), key=str.casefold)
        available = set(names) if sheets else set()
        expanded = []
        for sheet in sheets:
            try:
                rows = self._sheet(base, folder, sheet, available)
            except (OSError, ValueError):
                continue  # Keep original audio for malformed or incomplete sheets.
            expanded.extend(row for row, _, _ in rows)
            available.difference_update(rel.rpartition("/")[2] for _, rel, _ in rows)
        ordinary = [f"{folder}/{name}".lstrip("/") for name in names
                    if (not sheets or name in available) and Path(name).suffix.lower() in AUDIO_EXTENSIONS]
        return ordinary + expanded

    def _catalog_key(self, item: str | Track) -> str:
        # Python's stable sort keeps tracks from one sheet in INDEX order.
        if isinstance(item, str):
            return item.casefold()
        if item.id.startswith(self.prefix + "@cue:") and item.id.lower().endswith(".cue"):
            return item.id.removeprefix(self.prefix).split(":", 3)[-1].casefold()
        return item.title.casefold()

    def _locate(self, track_id: str) -> tuple[Path, str, sidecar.CueTrack | None]:
        if not track_id.startswith(self.prefix):
            raise SmbError("Трек из другой библиотеки")
        rel = track_id.removeprefix(self.prefix)
        if rel.startswith("@cue:") and rel.lower().endswith(".cue"):
            fields = rel.split(":", 3)
            if len(fields) == 4:
                folder, _, sheet = fields[-1].rpartition("/")
                base = self._resolve(folder)
                if self._visible(sheet) and "\\" not in sheet and ":" not in sheet:
                    try:
                        rows = self._sheet(base, folder, sheet, set(os.listdir(base)))
                        for row, audio, part in rows:
                            if row.id == track_id:
                                return self._resolve(audio), audio, part
                    except (ValueError, OSError):
                        pass  # A stale queue must never fall back to the full image.
            raise SmbError("CUE изменён или недоступен. Добавьте альбом заново")
        path = self._resolve(rel)
        if not self._audio(path):
            raise SmbError(f"Файл {self.source.upper()} не найден")
        return path, rel, None

    async def lyrics(self, track_id: str) -> list[dict]:
        def read() -> list[dict]:
            path, _, cue = self._locate(track_id)
            expected = path.with_suffix(".lrc").name
            names = [name for name in os.listdir(path.parent) if name.casefold() == expected.casefold()]
            if expected not in names and len(names) != 1:
                return []
            name = expected if expected in names else names[0]
            try:
                return sidecar.lyrics(sidecar.read_text(path.with_name(name)), cue)
            except (ValueError, OSError) as exc:
                raise SmbError("Не удалось прочитать файл LRC") from exc
        return await asyncio.to_thread(read)

    def _browse_sync(self, relpath: str) -> dict:
        target = self._resolve(relpath)
        if not target.is_dir():
            raise SmbError("Это не папка")
        dirs = []
        names, art = [], []
        try:
            with os.scandir(target) as entries:
                for entry in entries:
                    if not self._visible(entry.name):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        rel = f"{relpath.rstrip('/')}/{entry.name}".strip("/")
                        dirs.append({"name": entry.name, "path": rel})
                    elif entry.is_file(follow_symlinks=False):
                        if entry.name.lower().endswith((*AUDIO_EXTENSIONS, ".cue")):
                            names.append(entry.name)
                        elif entry.name.casefold() in COVER_NAMES:
                            art.append(entry.name)
            folder = relpath.strip("/")
            self._index_art(folder, art)
            items = self._catalog(target, folder, names)
            files = [self._metadata(target / Path(item).name, item) if isinstance(item, str) else item
                     for item in items]
        except OSError as exc:
            raise SmbError(f"Не удалось прочитать папку: {redact(exc)}") from exc
        dirs.sort(key=lambda item: item["name"].casefold())
        files.sort(key=self._catalog_key)
        parent = "/".join(relpath.strip("/").split("/")[:-1]) if relpath.strip("/") else ""
        crumbs = []
        acc = []
        for part in relpath.strip("/").split("/"):
            if not part:
                continue
            acc.append(part)
            crumbs.append({"name": part, "path": "/".join(acc)})
        return {
            "path": relpath.strip("/"),
            "parent": parent,
            "breadcrumbs": crumbs,
            "dirs": dirs,
            "tracks": [t.to_json() for t in files],
        }

    async def browse(self, relpath: str) -> dict:
        return await asyncio.to_thread(self._browse_sync, relpath)

    def _scan_all_sync(self) -> list[str | Track]:
        root = self._require_online()
        result: list[str | Track] = []
        pending = [root]
        while pending:
            base = pending.pop()
            folder = base.relative_to(root).as_posix() if base != root else ""
            names = []
            try:
                # Use cached directory entry types instead of two stat calls per NAS file.
                with os.scandir(base) as entries:
                    for entry in entries:
                        if not self._visible(entry.name):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            names.append(entry.name)
            except OSError as exc:
                if base != root and isinstance(exc, (PermissionError, FileNotFoundError)):
                    log.debug("Skipping unavailable subdirectory: %s", type(exc).__name__)
                    continue
                raise SmbError("Не удалось прочитать каталог библиотеки") from exc
            self._index_art(folder, names)
            result.extend(self._catalog(base, folder, names))
        result.sort(key=self._catalog_key)
        return result

    async def all_tracks(self, offset: int = 0, limit: int = 100) -> list[Track]:
        now = time.time()
        if now - self._all_cache[0] > 60:
            files = await asyncio.to_thread(self._scan_all_sync)
            self._all_cache = (now, files)
        root = self.root()
        page = self._all_cache[1][max(0, offset): max(0, offset) + max(1, min(200, limit))]
        return await asyncio.to_thread(
            lambda: [self._metadata(root / rel, rel) if isinstance(rel, str) else rel for rel in page]
        )

    async def file_uri(self, track_id: str, *, track: Optional[Track] = None) -> str:
        path, rel, part = await asyncio.to_thread(self._locate, track_id)
        if track is not None:
            directory = rel.rpartition("/")[0]
            if self._cover_key(directory) not in self._art:
                try:
                    names = await asyncio.to_thread(os.listdir, path.parent)
                    self._index_art(directory, names)
                except OSError as exc:
                    log.debug("Folder cover scan: %s",type(exc).__name__)
            metadata = await asyncio.to_thread(self._metadata, path, rel)
            track.cover_art = metadata.cover_art
            track.bitrate = metadata.bitrate
            track.bit_depth = metadata.bit_depth
            track.sample_rate = metadata.sample_rate
        return part.uri(path) if part else path.as_uri()

    async def folder_tracks(self, relpath: str) -> list[Track]:
        data = await self.browse(relpath)
        return [Track.from_json(item) for item in data.get("tracks", [])]


class SmbLibrary(_SmbMount, MountedFiles):
    def snapshot(self) -> dict:
        return self.public_settings()
