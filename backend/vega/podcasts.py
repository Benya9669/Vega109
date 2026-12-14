"""RSS subscriptions, private enclosure URLs and a bounded public HTTP client."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import sqlite3
import time
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager, closing
from pathlib import Path
from urllib.parse import urljoin

import aiohttp

from . import __version__
from .inputs import PublicResolver, public_url
from .model import Track
from .remote_media import thumbnail

RSS_LIMIT = 4 * 1024 * 1024
PAGE = 50
AUDIO = {"audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a",
         "audio/aac": "aac", "audio/ogg": "ogg", "audio/opus": "opus", "audio/flac": "flac",
         "audio/x-flac": "flac", "application/ogg": "ogg"}


def audio_prefix(data: bytes) -> bool:
    # Do not let a playlist or HTML enclosure reach mpv as a playable URL list.
    return (data.startswith((b"ID3", b"OggS", b"fLaC")) or data[4:8] == b"ftyp"
            or (len(data) >= 2 and data[0] == 255 and data[1] & 0xE0 == 0xE0))


def _id(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _title(node: ET.Element) -> str:
    return " ".join((node.findtext("title") or "").split())[:220]


def _duration(value: str) -> int:
    if not re.fullmatch(r"\d{1,6}(?::[0-5]?\d){0,2}(?:\.\d{1,4})?", value):
        return 0
    seconds = 0
    for part in value.split(".")[0].split(":"):
        seconds = seconds * 60 + int(part)
    return seconds if seconds <= 7*86400 else 0


def _link(base: str, link: str) -> str:
    if not link:
        return ""
    try:
        return public_url(urljoin(base, link.strip()))
    except (ValueError, UnicodeError):
        return ""


def parse_feed(raw: bytes, base: str, feed_id: str) -> tuple[str, str, list]:
    if len(raw) > RSS_LIMIT or b"\0" in raw or b"<!DOCTYPE" in raw:
        raise ValueError("Недопустимый формат или размер RSS")
    try:
        root = ET.fromstring(raw.decode("utf-8-sig"))
    except (ET.ParseError, UnicodeError, LookupError) as exc:
        raise ValueError("Нужна RSS-лента в UTF-8") from exc
    channel = root.find("channel")
    if channel is None or not _title(channel):
        raise ValueError("Не найден канал RSS")
    image = channel.find("{*}image[@href]")
    art = _link(base, image.get("href") if image is not None else channel.findtext("image/url"))
    episodes = {}
    for item in channel.iterfind("item"):
        for media in item.iterfind("enclosure"):
            url = _link(base, media.get("url", ""))
            mime = media.get("type", "").lower().split(";")[0].strip()
            suffix = AUDIO.get(mime)
            if not suffix and mime in ("", "application/octet-stream"):
                suffix = url.partition("?")[0].split(".")[-1].lower()
            if not url or suffix not in AUDIO.values():
                continue
            guid = (item.findtext("guid") or "").strip() or url
            key = _id(feed_id + "\0" + guid)
            duration = _duration((item.findtext("{*}duration") or "").strip())
            episodes.setdefault(key, (key, feed_id, _title(item) or "Выпуск", url, duration, suffix, len(episodes)))
            break
        if len(episodes) >= 2000:
            break
    if not episodes:
        raise ValueError("В RSS нет поддерживаемых аудиовыпусков")
    return _title(channel), art, list(episodes.values())


@asynccontextmanager
async def remote(url: str, byte_range: str = ""):
    # Validate each redirect before DNS. PublicResolver checks the exact
    # addresses used by aiohttp, including when a DNS record changes.
    headers = {"Accept-Encoding": "identity", "User-Agent": f"Vega-109/{__version__}"}
    if byte_range:
        if not re.fullmatch(r"bytes=\d{1,18}-\d{0,18}", byte_range):
            raise ValueError("Неверный диапазон")
        headers["Range"] = byte_range
    timeout = aiohttp.ClientTimeout(total=None, connect=6, sock_read=15)
    connector = aiohttp.TCPConnector(resolver=PublicResolver())
    async with aiohttp.ClientSession(connector=connector, headers=headers, timeout=timeout,
                                     cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=False) as client:
        for _ in range(7):
            async with client.get(public_url(url), allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = _link(str(response.url), response.headers.get("Location", ""))
                    if not url or (response.url.scheme == "https" and url.startswith("http:")):
                        raise ValueError("Недопустимое перенаправление")
                    continue
                if (response.status not in (200, 206)
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise ValueError("Сервер не вернул данные")
                yield response
                return
        raise ValueError("Слишком много перенаправлений")


async def fetch(url: str) -> tuple[bytes, str]:
    async with asyncio.timeout(18), remote(url) as response:
        data = bytearray()
        async for part in response.content.iter_chunked(32768):
            if len(data) + len(part) > RSS_LIMIT:
                raise ValueError("Ответ слишком большой")
            data.extend(part)
        return bytes(data), str(response.url)


class Podcasts:
    def __init__(self, path: Path):
        self.path = path
        self.lock = asyncio.Lock()
        self.revision = 0
        self.streams: dict[str, tuple[str, str]] = {}

    def _open(self) -> sqlite3.Connection:
        if not self.path.exists():
            self.path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("""CREATE TABLE IF NOT EXISTS feeds
            (id TEXT PRIMARY KEY, title TEXT, url TEXT, art TEXT, updated INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS episodes
            (id TEXT PRIMARY KEY, feed TEXT REFERENCES feeds(id) ON DELETE CASCADE,
             title TEXT, url TEXT, duration INTEGER, suffix TEXT, ordinal INTEGER)""")
        db.execute("CREATE INDEX IF NOT EXISTS by_feed ON episodes(feed, ordinal)")
        return db

    def _url(self, key: str, art: bool = False) -> str:
        with closing(self._open()) as db:
            row = db.execute("SELECT url, art FROM feeds WHERE id=?", (key,)).fetchone()
            if not row:
                raise ValueError("Подписка не найдена")
            return row["art" if art else "url"]

    def _store(self, key: str, url: str, data: tuple[str, str, list]) -> None:
        title, art, episodes = data
        with closing(self._open()) as db, db:
            db.execute("""INSERT INTO feeds VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                title=excluded.title, art=excluded.art, updated=excluded.updated""",
                       (key, title, url, art, int(time.time())))
            # Retain earlier enclosures for mixed queues when the RSS window rolls.
            db.execute("UPDATE episodes SET ordinal=ordinal+2000 WHERE feed=?", (key,))
            db.executemany("INSERT OR REPLACE INTO episodes VALUES(?,?,?,?,?,?,?)", episodes)

    def _remove(self, key: str) -> None:
        with closing(self._open()) as db, db:
            if not db.execute("DELETE FROM feeds WHERE id=?", (key,)).rowcount:
                raise ValueError("Подписка не найдена")

    async def change(self, action: str, data: dict) -> str:
        if self.lock.locked():
            raise ValueError("Дождитесь обновления подписок")
        async with self.lock:
            key = str(data.get("id", ""))
            if action == "remove":
                await asyncio.to_thread(self._remove, key)
                key = ""
            else:
                if action == "subscribe":
                    try:
                        url = public_url(data.get("url"))
                    except (ValueError, UnicodeError) as exc:
                        raise ValueError("Укажите публичный адрес RSS по HTTP или HTTPS") from exc
                    key = _id(url)
                elif action == "refresh":
                    url = await asyncio.to_thread(self._url, key)
                else:
                    raise ValueError("Неизвестная команда подписки")
                try:
                    raw, base = await fetch(url)
                except (aiohttp.ClientError, OSError, ValueError) as exc:
                    raise ValueError("Не удалось получить RSS. Проверьте адрес и соединение") from exc
                parsed = await asyncio.to_thread(parse_feed, raw, base, key)
                await asyncio.to_thread(self._store, key, url, parsed)
            self.revision += 1
            return key

    def page(self, key: str, offset: int) -> dict:
        with closing(self._open()) as db:
            if not key:
                feeds = db.execute("""SELECT f.id, f.title, f.updated, count(e.id) AS total
                    FROM feeds f LEFT JOIN episodes e ON f.id=e.feed GROUP BY f.id ORDER BY f.title""")
                return {"feeds": [dict(row) for row in feeds]}
            feed = db.execute("SELECT title,art FROM feeds WHERE id=?", (key,)).fetchone()
            if not feed:
                raise ValueError("Подписка не найдена")
            rows = db.execute("""SELECT id,title,duration,suffix FROM episodes
                WHERE feed=? ORDER BY ordinal LIMIT ? OFFSET ?""", (key, PAGE+1, offset)).fetchall()
            items = [Track(**dict(row), source="podcast", artist=feed["title"],
                           cover_art="podcast-art-"+key if feed["art"] else None).to_json()
                     for row in rows[:PAGE]]
            return {"id": key, "title": feed["title"], "tracks": items, "offset": offset,
                    "more": len(rows) > PAGE, "limit": PAGE}

    def _episode(self, key: str) -> tuple[str, str]:
        with closing(self._open()) as db:
            row = db.execute("SELECT url, suffix FROM episodes WHERE id=?", (key,)).fetchone()
            if not row:
                raise ValueError("Выпуск недоступен. Проверьте подписку")
            return row["url"], row["suffix"]

    async def stream_path(self, key: str) -> str:
        episode = await asyncio.to_thread(self._episode, key)
        token = secrets.token_urlsafe(32)
        if len(self.streams) >= 8:
            del self.streams[next(iter(self.streams))]
        self.streams[token] = episode
        return "/internal/podcast/" + token

    async def cover(self, key: str, size: int) -> bytes:
        url = await asyncio.to_thread(self._url, key, True)
        if not url:
            raise ValueError("Нет обложки")
        raw, _ = await fetch(url)
        return await asyncio.to_thread(thumbnail, raw, size)
