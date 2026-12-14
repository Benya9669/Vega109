"""Read-only WebDAV music library. Only the server sees the credentials."""
from __future__ import annotations

import asyncio
import base64
import hmac
import re
import secrets
import xml.etree.ElementTree as ET
from collections import deque
from contextlib import asynccontextmanager
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urlsplit

import aiohttp
from yarl import URL

from . import sidecar
from .model import Track
from .smb import AUDIO_EXTENSIONS, CONTENT_TYPES, COVER_NAMES, SKIP_DIRS

PROPS = b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>'
MAX_XML = 4 * 1024 * 1024


class DavError(RuntimeError):
    """Only fixed, user-facing descriptions. Never include a URL or headers."""


def _check_path(path: str) -> str:
    if path and (len(path.encode("utf8")) > 2048 or not path.isprintable()
                 or "\\" in path or any(p in ("", ".", "..") for p in path.split("/"))
                 or re.search(r"%(?:2e|2f|5c|00|25)", path, re.I)):
        raise DavError("Недопустимый путь WebDAV")
    return path


def _decoded(raw: str) -> str:
    if re.search(r"%(?:2f|5c|00)|%(?![0-9a-f]{2})", raw, re.I):
        raise DavError("Некорректный адрес WebDAV")
    return _check_path(unquote(raw.removeprefix("/").removesuffix("/"), errors="strict"))


def settings(data: dict, previous: dict) -> dict:
    url, user, password = (data.get(key, "") for key in ("url", "username", "password"))
    if not all(isinstance(s, str) and len(s) <= 2048 for s in (url, user, password)):
        raise DavError("Проверьте параметры WebDAV")
    user = user.strip()
    if ":" in user or any(c in user+password for c in "\r\n\0"):
        raise DavError("Проверьте логин и пароль")
    try:
        parts = urlsplit(url.strip())
        base = URL(url.strip())
        if (parts.scheme not in ("https", "http") or not base.host or not base.port
                or parts.username is not None or parts.password is not None or not url.isprintable()
                or "?" in url or "#" in url or "\\" in url):
            raise ValueError
        path = _decoded(parts.path)
        normalized = str(base.origin()) + "/" + (quote(path)+"/" if path else "")
    except (ValueError, UnicodeError) as exc:
        raise DavError("Укажите HTTP(S)-адрес папки без пароля и параметров") from exc
    if not password and user and (normalized, user) == (previous.get("url"), previous.get("username")):
        password = previous.get("password", "")
    if bool(user) != bool(password):
        raise DavError("Введите логин и пароль вместе или оставьте оба поля пустыми")
    return {"url": normalized, "username": user, "password": password}


def entries(raw: bytes, directory: URL) -> dict[str, bool]:
    """Accept only the requested collection and its immediate children."""
    if len(raw) > MAX_XML or b"<!DOCTYPE" in raw or b"\0" in raw:
        raise DavError("Недопустимый ответ WebDAV")
    try:
        root = ET.fromstring(raw.decode("utf-8-sig"))
    except (UnicodeError, ET.ParseError, LookupError) as exc:
        raise DavError("Сервер не вернул список WebDAV в UTF-8") from exc
    if root.tag != "{DAV:}multistatus":
        raise DavError("По адресу нет папки WebDAV")
    parent = _decoded(directory.raw_path)
    prefix = parent + "/" if parent else ""
    found = {}
    collection = False
    for response in root.iterfind("{DAV:}response"):
        href = (response.findtext("{DAV:}href") or "").strip()
        try:
            parts = urlsplit(href)
            if (not href or href.startswith("//") or parts.username is not None or parts.query
                    or parts.fragment or "\\" in href or not href.isprintable()):
                continue
            if parts.scheme and URL(href).origin() != directory.origin():
                continue
            path = _decoded(parts.path)
            if not parts.path.startswith("/"):
                path = prefix + path
        except (ValueError, DavError, UnicodeError):
            continue
        for prop in response.iterfind("{DAV:}propstat"):
            if not re.match(r"HTTP/\S+\s+2\d\d\b", prop.findtext("{DAV:}status", "").strip()):
                continue
            kind = prop.find("{DAV:}prop/{DAV:}resourcetype")
            if kind is None:
                continue
            folder = kind.find("{DAV:}collection") is not None
            if path == parent:
                collection = folder
            elif path.startswith(prefix):
                name = path[len(prefix):]
                if name and "/" not in name and not name.startswith(".") and name not in SKIP_DIRS:
                    found[name] = folder
            break
    if not collection:
        raise DavError("Папка не подтверждена сервером. Проверьте адрес WebDAV")
    return dict(sorted(found.items(), key=lambda row: row[0].casefold()))


class DavLibrary:
    def __init__(self, config: dict, secret: str):
        self.config = config
        self.configured = bool(config.get("url"))
        self.revision = secrets.token_hex(8)
        identity = config.get("url", "") + "\0" + config.get("username", "")
        self._key = hmac.digest(secret.encode(), b"webdav\0"+identity.encode(), "sha256")
        self.base = URL(config["url"], encoded=True) if self.configured else None
        self.streams: dict[str, str] = {}
        self.status = "unknown" if self.configured else "disabled"
        self.catalog = DavCatalog(self)

    def snapshot(self) -> dict:
        return {"configured": self.configured, "status": self.status, "revision": self.revision}

    def public_settings(self) -> dict:
        return {**self.snapshot(), "url": self.config.get("url", ""),
                "username": self.config.get("username", ""), "has_password": bool(self.config.get("password"))}

    def _url(self, path: str, folder: bool = False) -> URL:
        if not self.base:
            raise DavError("Подключите WebDAV")
        return URL(str(self.base) + quote(_check_path(path)) + ("/" if path and folder else ""), encoded=True)

    def _id(self, path: str) -> str:
        value = path.encode()
        tag = hmac.digest(self._key, value, "sha256")[:16]
        return base64.urlsafe_b64encode(tag+value).decode().rstrip("=")

    def resolve(self, key: str, art: bool = False) -> str:
        if not self.configured or not re.fullmatch(r"[a-zA-Z0-9_-]{23,2800}", key):
            raise DavError("Проверьте библиотеку WebDAV")
        try:
            data = base64.urlsafe_b64decode(key+"="*(-len(key)%4))
            path = _check_path(data[16:].decode())
        except (ValueError, UnicodeError) as exc:
            raise DavError("Некорректная запись WebDAV") from exc
        allowed = (PurePosixPath(path).name.lower() in COVER_NAMES if art else
                   PurePosixPath(path).suffix.lower() in AUDIO_EXTENSIONS)
        if not allowed or not hmac.compare_digest(self._id(path), key):
            raise DavError("Файл из другой библиотеки WebDAV. Выберите его заново")
        return path

    @asynccontextmanager
    async def _request(self, url: URL, *, folder: bool = False, byte_range: str = ""):
        headers = {"Accept-Encoding":"identity"}
        if self.config.get("username"):
            pair = self.config["username"] + ":" + self.config["password"]
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        if folder:
            headers.update({"Depth":"1", "Content-Type":"application/xml; charset=utf-8"})
        if byte_range:
            if not re.fullmatch(r"bytes=\d{1,18}-\d{0,18}", byte_range):
                raise DavError("Некорректный диапазон")
            headers["Range"] = byte_range
        timeout = aiohttp.ClientTimeout(total=18 if folder else None, connect=6, sock_read=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False,
                                             cookie_jar=aiohttp.DummyCookieJar()) as client:
                async with client.request("PROPFIND" if folder else "GET", url, headers=headers,
                                          data=PROPS if folder else None, allow_redirects=False) as response:
                    if response.status in (401,403):
                        raise DavError("WebDAV отклонил логин, пароль или доступ к папке")
                    if 300 <= response.status < 400:
                        raise DavError("Укажите конечный адрес WebDAV без перенаправления")
                    if response.status not in ((207,) if folder else (200,206)):
                        raise DavError("WebDAV не вернул запрошенный файл или папку")
                    if response.headers.get("Content-Encoding","identity").lower() != "identity":
                        raise DavError("Сервер вернул сжатый ответ WebDAV")
                    yield response
        except (OSError, aiohttp.ClientError, ValueError) as exc:
            raise DavError("WebDAV недоступен. Проверьте сеть и сертификат") from exc

    async def _read(self, url: URL, limit: int, folder: bool = False) -> bytes:
        try:
            async with asyncio.timeout(20), self._request(url, folder=folder) as response:
                data = bytearray()
                async for part in response.content.iter_chunked(32768):
                    if len(data)+len(part) > limit:
                        raise DavError("Слишком большой ответ WebDAV")
                    data.extend(part)
                return bytes(data)
        except TimeoutError as exc:
            raise DavError("Сервер WebDAV отвечает слишком долго") from exc

    async def _directory(self, folder: str) -> tuple[list[dict], list[tuple[str, str | None]]]:
        url = self._url(folder, True)
        try:
            raw = await self._read(url, MAX_XML, True)
            files = await asyncio.to_thread(entries, raw, url)
        except DavError:
            self.status = "error"
            raise
        self.status = "online"
        prefix = folder + "/" if folder else ""
        names = {name.lower():name for name, is_dir in files.items() if not is_dir}
        image = next((names[n] for n in COVER_NAMES if n in names), None)
        art = "dav-art-" + self._id(prefix + image) if image else None
        dirs = [{"name": n, "path": prefix+n} for n, is_dir in files.items() if is_dir]
        tracks = [(prefix+n, art) for n, is_dir in files.items()
                  if not is_dir and PurePosixPath(n).suffix.lower() in AUDIO_EXTENSIONS]
        return dirs, tracks

    def _track(self, path: str, art: str | None) -> dict:
        item = PurePosixPath(path)
        suffix = item.suffix.lower()
        return Track(id=self._id(path), title=item.stem, album=item.parent.name,
                     artist=item.parent.parent.name, source="webdav", cover_art=art,
                     suffix=suffix[1:], content_type=CONTENT_TYPES.get(suffix)).to_json()

    async def browse(self, path: str) -> dict:
        dirs, songs = await self._directory(path)
        parts = path.split("/") if path else []
        crumbs = [{"name": name, "path": "/".join(parts[:i+1])} for i, name in enumerate(parts)]
        return {"path": path, "parent": path.rpartition("/")[0], "breadcrumbs": crumbs, "dirs": dirs,
                "tracks": [self._track(*song) for song in songs]}

    def stream_path(self, key: str) -> str:
        path = self.resolve(key)
        token = secrets.token_urlsafe(32)
        if len(self.streams) >= 8:
            del self.streams[next(iter(self.streams))]
        self.streams[token] = path
        return "/internal/webdav/"+token

    def stream(self, path: str, byte_range: str):
        return self._request(self._url(path), byte_range=byte_range)

    async def cover(self, key: str, size: int) -> bytes:
        from .remote_media import thumbnail
        data = await self._read(self._url(self.resolve(key, art=True)), MAX_XML)
        return await asyncio.to_thread(thumbnail, data, size)

    async def lyrics(self, key: str) -> list[dict]:
        path = PurePosixPath(self.resolve(key)).with_suffix(".lrc")
        raw = await self._read(self._url(str(path)), sidecar.MAX_BYTES)
        try:
            return sidecar.lyrics(sidecar.decode_text(raw))
        except ValueError as exc:
            raise DavError("Не удалось прочитать LRC из WebDAV") from exc


class DavCatalog:
    """A separate cursor for the indexer prevents UI refreshes from resetting it."""

    def __init__(self, library: DavLibrary, *, indexing: bool = False):
        self.library = library
        self.indexing = indexing
        self._lock = asyncio.Lock()
        self._remaining = deque([""])
        self._files: list[tuple[str, str | None]] = []
        self._start = 0

    async def tracks(self, offset: int, limit: int) -> dict:
        async with self._lock:
            if self.indexing:
                if offset != self._start:
                    raise DavError("Нарушен порядок индексации WebDAV")
            elif not offset:
                self._remaining = deque([""])
                self._files.clear()
            first = offset - self._start
            while self._remaining and len(self._files) < first + limit:
                dirs, songs = await self.library._directory(self._remaining[0])
                if self._start + len(self._files) + len(songs) > 250000 or len(self._remaining) + len(dirs) > 50000:
                    raise DavError("Слишком большая библиотека. Укажите вложенную папку WebDAV")
                self._remaining.popleft()
                self._remaining.extend(item["path"] for item in dirs)
                self._files.extend(songs)
            items = [self.library._track(*song) for song in self._files[first:first+limit]]
            more = bool(self._remaining) or len(self._files) > first + limit
            if self.indexing:
                # Indexed rows are already in SQLite by the next page.
                del self._files[:len(items)]
                self._start += len(items)
            return {"items": items, "offset": offset, "limit": limit, "has_more": more}
