from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import ssl
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from .model import Album, Artist, Playlist, Track
from .state import redact

log = logging.getLogger("vega.nextcloud")

FLAC_STREAMINFO_PREFIX_SIZE = 42


def flac_stream_info(prefix: bytes | bytearray) -> tuple[int, int] | None:
    """Return bit depth and sample rate from a native FLAC stream prefix."""
    if (
        len(prefix) < FLAC_STREAMINFO_PREFIX_SIZE
        or prefix[:4] != b"fLaC"
        or prefix[4] & 0x7F
        or prefix[5:8] != b"\x00\x00\x22"
    ):
        return None
    # RFC 9639 §8.2: 20-bit rate, 3-bit channel count, 5-bit depth,
    # followed by the high four bits of the total sample count.
    packed = int.from_bytes(prefix[18:22], "big")
    sample_rate = packed >> 12
    bit_depth = ((packed >> 4) & 0x1F) + 1
    return (bit_depth, sample_rate) if sample_rate and bit_depth >= 4 else None


class NextcloudError(RuntimeError):
    def __init__(self, message: str, *, code: int = 0, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint

    def to_json(self) -> dict:
        return {"message": self.message, "code": self.code, "hint": self.hint}


def normalize_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        raise NextcloudError("Укажите URL Subsonic из приложения Music")
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise NextcloudError("URL должен начинаться с http:// или https://")
    if not parts.netloc:
        raise NextcloudError("В URL не указан сервер")
    path = parts.path.rstrip("/")
    if path.endswith("/rest"):
        path = path[: -len("/rest")].rstrip("/")
    if path.endswith("/subsonic"):
        base = path
    elif path.endswith("/apps/music"):
        base = path + "/subsonic"
    elif path.endswith("/index.php/apps/music"):
        base = path + "/subsonic"
    elif "apps/music/subsonic" in path:
        base = path
    elif not path:
        raise NextcloudError(
            "Это не URL Subsonic. Скопируйте адрес из Music → Настройки → Subsonic",
            hint="Обычно он оканчивается на /index.php/apps/music/subsonic",
        )
    else:
        raise NextcloudError(
            "В URL нет /apps/music/subsonic",
            hint="Используйте полный адрес, который показывает приложение Music.",
        )
    return urlunsplit((parts.scheme, parts.netloc, base + "/rest", "", ""))


def _safe_error_text(exc: BaseException) -> str:
    return redact(str(exc))


def _friendly_http_error(status: int, path: str) -> NextcloudError:
    if status in (401, 403):
        return NextcloudError(
            "Nextcloud отклонил запрос",
            hint="Проверьте API-ключ Music и имя пользователя для старых версий.",
        )
    if status == 404:
        return NextcloudError(
            "Адрес Subsonic не найден (HTTP 404)",
            hint="Проверьте URL: он должен оканчиваться на /apps/music/subsonic.",
        )
    if status >= 500:
        return NextcloudError(
            f"Ошибка сервера Nextcloud (HTTP {status})",
            hint="Попробуйте открыть Music в браузере и проверить журнал Nextcloud.",
        )
    return NextcloudError(f"Nextcloud ответил HTTP {status}")


def _sniff_image(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"GIF8"):
        return "image/gif"
    return "application/octet-stream"


@dataclass
class ConnectionInfo:
    server: str
    version: str
    auth: str
    username: str

    def to_json(self) -> dict:
        return {
            "server": self.server,
            "version": self.version,
            "auth": self.auth,
            "username": self.username,
        }


class NextcloudClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        username: str = "",
        *,
        cache_dir: str | os.PathLike,
        secret: str,
        session: Optional[aiohttp.ClientSession] = None,
        timeout: float = 30.0,
    ):
        self.base_url = normalize_url(base_url)
        self.api_key = (api_key or "").strip()
        self.username = (username or "").strip()
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.secret = secret.encode("utf-8")
        self._cover_scope = hmac.new(self.secret, json.dumps(
            [self.base_url,self.username,self.api_key]).encode(),hashlib.sha256).hexdigest()
        self._cover_locks = [asyncio.Lock() for _ in range(32)]
        self._own_session = session is None
        self._session = session
        self.timeout = timeout
        self.auth_mode: Optional[str] = None
        self.status = "unknown"
        self.last_error: Optional[str] = None
        self.last_check = 0.0
        self.info: Optional[ConnectionInfo] = None
        self._artists_cache: tuple[float, list[Artist]] | None = None

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    async def start(self) -> None:
        if self._session is None:
            context = ssl.create_default_context()
            connector = aiohttp.TCPConnector(ssl=context, limit=8, ttl_dns_cache=300)
            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=aiohttp.ClientTimeout(total=self.timeout, connect=12, sock_read=self.timeout),
                headers={"User-Agent": "Vega/0.2 (Orange Pi audio player)"},
            )

    async def close(self) -> None:
        if self._own_session and self._session is not None:
            await self._session.close()
            self._session = None

    def _params(self, mode: str) -> dict[str, str]:
        params = {"c": "Vega", "v": "1.16.1", "f": "json"}
        if mode == "apiKey":
            params["apiKey"] = self.api_key
        else:
            params["u"] = self.username
            params["p"] = self.api_key
        return params

    async def _call(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
        try_legacy: bool = True,
    ) -> dict:
        if not self.configured:
            raise NextcloudError("Nextcloud ещё не настроен")
        if self._session is None:
            await self.start()
        assert self._session is not None
        modes: list[str] = []
        if self.auth_mode:
            modes.append(self.auth_mode)
        if "apiKey" not in modes:
            modes.append("apiKey")
        if try_legacy and self.username and "legacy" not in modes:
            modes.append("legacy")

        last_error: Optional[NextcloudError] = None
        for index, mode in enumerate(modes):
            query = self._params(mode)
            for key, value in (params or {}).items():
                if value is not None:
                    query[key] = value
            url = self.base_url + "/" + method
            try:
                async with self._session.get(
                    url,
                    params=query,
                    timeout=aiohttp.ClientTimeout(total=timeout or self.timeout),
                ) as response:
                    if method == "getLyricsBySongId":
                        if response.status in (404, 405, 501):
                            return {}
                        raw = bytearray()
                        async for chunk in response.content.iter_chunked(16384):
                            raw.extend(chunk)
                            if len(raw) > 1024 * 1024:
                                raise NextcloudError("Слишком большой текст песни")
                        body = raw.decode("utf-8-sig", errors="replace")
                    else:
                        body = await response.text(errors="replace")
                    if response.status != 200:
                        raise _friendly_http_error(response.status, method)
                    try:
                        payload = json.loads(body)
                    except ValueError:
                        raise NextcloudError(
                            "Nextcloud вернул не JSON",
                            hint="Скорее всего, URL указывает не на Subsonic API или сервер требует вход.",
                        )
                    data = payload.get("subsonic-response") if isinstance(payload, dict) else None
                    if not isinstance(data, dict):
                        raise NextcloudError(
                            "Неожиданный ответ Subsonic",
                            hint="Проверьте URL и версию приложения Music.",
                        )
                    if data.get("status") == "failed":
                        error = data.get("error") or {}
                        code = int(error.get("code") or 0)
                        message = str(error.get("message") or "Ошибка Subsonic")
                        last_error = self._map_subsonic_error(code, message)
                        # API-key support was added in newer Music.  Older
                        # servers answer "authentication required" or
                        # "invalid API key" and need the username+key login.
                        if mode == "apiKey" and index + 1 < len(modes):
                            continue
                        raise last_error
                    if mode != self.auth_mode:
                        self.auth_mode = mode
                    self.status = "online"
                    self.last_error = None
                    self.last_check = time.time()
                    return data
            except NextcloudError as exc:
                if exc.code in (10, 40, 41, 43, 44) and mode == "apiKey" and index + 1 < len(modes):
                    last_error = exc
                    continue
                if method not in ("scrobble", "getLyricsBySongId"):
                    self._mark_offline(exc.message)
                raise
            except asyncio.TimeoutError:
                err = NextcloudError(
                    "Nextcloud не ответил вовремя",
                    hint="Проверьте Wi-Fi и доступность сервера из домашней сети.",
                )
                self._mark_offline(err.message)
                raise err
            except aiohttp.ClientConnectorCertificateError as exc:
                err = NextcloudError(
                    "HTTPS-сертификат Nextcloud не доверен",
                    hint="Установите корневой сертификат домашнего CA: update-ca-certificates, затем перезапустите vega.",
                )
                self._mark_offline(err.message)
                raise err from exc
            except ssl.SSLCertVerificationError as exc:
                err = NextcloudError(
                    "HTTPS-сертификат Nextcloud не доверен",
                    hint="Установите корневой сертификат домашнего CA в системное хранилище.",
                )
                self._mark_offline(err.message)
                raise err from exc
            except aiohttp.ClientError as exc:
                err = NextcloudError(
                    "Не удалось подключиться к Nextcloud",
                    hint=_safe_error_text(exc),
                )
                self._mark_offline(err.message)
                raise err from exc
            except OSError as exc:
                err = NextcloudError("Сетевая ошибка Nextcloud", hint=_safe_error_text(exc))
                self._mark_offline(err.message)
                raise err from exc
        if last_error:
            raise last_error
        raise NextcloudError("Не удалось авторизоваться в Nextcloud")

    def _map_subsonic_error(self, code: int, message: str) -> NextcloudError:
        if code == 40:
            return NextcloudError(
                "Неверное имя пользователя или API-ключ",
                code=code,
                hint="Для старых версий Music укажите имя пользователя, ключ используется как пароль.",
            )
        if code == 44:
            return NextcloudError(
                "Nextcloud не принял API-ключ",
                code=code,
                hint="Создайте новый ключ в Music → Настройки → Subsonic и вставьте его целиком.",
            )
        if code == 10:
            return NextcloudError(
                "Nextcloud требует авторизацию",
                code=code,
                hint="Проверьте, что URL оканчивается на /subsonic, и укажите имя пользователя для старых версий.",
            )
        if code == 41:
            return NextcloudError(
                "Сервер не поддерживает token-аутентификацию", code=code
            )
        return NextcloudError(f"Nextcloud Music: {message}", code=code)

    def _mark_offline(self, message: str) -> None:
        self.status = "offline"
        self.last_error = redact(message)

    async def ping(self, *, timeout: float = 12.0) -> ConnectionInfo:
        data = await self._call("ping", timeout=timeout)
        version = str(data.get("version") or "")
        server = str(data.get("type") or "Nextcloud Music")
        username = self.username
        try:
            token = await self._call("tokenInfo", timeout=min(timeout, 8.0))
            token_info = token.get("tokenInfo") or {}
            username = str(token_info.get("username") or username)
        except NextcloudError:
            pass
        self.info = ConnectionInfo(server=server, version=version, auth=self.auth_mode or "", username=username)
        self.status = "online"
        self.last_error = None
        self.last_check = time.time()
        return self.info

    async def check(self) -> None:
        try:
            await self.ping()
        except NextcloudError:
            pass

    async def all_tracks(self, offset: int = 0, limit: int = 100) -> list[Track]:
        offset = max(0, int(offset))
        limit = max(1, min(200, int(limit)))
        # Feishin and most Subsonic clients enumerate the whole library with an
        # empty search3 query.  getSongList is a Nextcloud Music extension and
        # is not present on every server/version.
        try:
            data = await self._call(
                "search3",
                {
                    "query": "",
                    "songCount": limit,
                    "songOffset": offset,
                    "albumCount": 0,
                    "albumOffset": 0,
                    "artistCount": 0,
                    "artistOffset": 0,
                },
            )
            songs = ((data.get("searchResult3") or {}).get("song") or [])
            if isinstance(songs, dict):
                songs = [songs]
            return [Track.from_subsonic(song) for song in songs if isinstance(song, dict)]
        except NextcloudError:
            try:
                data = await self._call(
                    "getSongList",
                    {"type": "alphabeticalByName", "size": limit, "offset": offset},
                )
            except NextcloudError as exc:
                raise NextcloudError(
                    "Сервер не отдаёт список всех треков",
                    hint=(
                        "Ни search3 с пустым запросом, ни getSongList не вернули "
                        "список. Проверьте права API-ключа Music."
                    ),
                ) from exc
            songs = ((data.get("songList") or {}).get("song") or [])
            if isinstance(songs, dict):
                songs = [songs]
            return [Track.from_subsonic(song) for song in songs if isinstance(song, dict)]

    async def albums(self, offset: int = 0, limit: int = 50) -> list[Album]:
        offset = max(0, int(offset))
        limit = max(1, min(500, int(limit)))
        data = await self._call(
            "getAlbumList2",
            {"type": "alphabeticalByName", "size": limit, "offset": offset},
        )
        albums = ((data.get("albumList2") or {}).get("album") or [])
        if isinstance(albums, dict):
            albums = [albums]
        return [Album.from_subsonic(a) for a in albums if isinstance(a, dict)]

    async def artists(self, offset: int = 0, limit: int = 100, *, refresh: bool = False) -> list[Artist]:
        offset = max(0, int(offset))
        limit = max(1, min(500, int(limit)))
        if self._artists_cache and not refresh and time.time() - self._artists_cache[0] < 120:
            artists = self._artists_cache[1]
        else:
            data = await self._call("getArtists")
            root = data.get("artists") or {}
            indexes = root.get("index") or []
            if isinstance(indexes, dict):
                indexes = [indexes]
            artists = []
            for index in indexes:
                if not isinstance(index, dict):
                    continue
                entries = index.get("artist") or []
                if isinstance(entries, dict):
                    entries = [entries]
                for a in entries:
                    if not isinstance(a, dict):
                        continue
                    artists.append(
                        Artist(
                            id=str(a.get("id", "")),
                            name=str(a.get("name") or "Без имени"),
                            album_count=int(a.get("albumCount") or 0),
                            cover_art=a.get("coverArt"),
                        )
                    )
            artists.sort(key=lambda a: a.name.casefold())
            self._artists_cache = (time.time(), artists)
        return artists[offset : offset + limit]

    async def artist(self, artist_id: str) -> tuple[dict, list[Album]]:
        data = await self._call("getArtist", {"id": artist_id})
        root = data.get("artist") or {}
        albums = root.get("album") or []
        if isinstance(albums, dict):
            albums = [albums]
        return root, [Album.from_subsonic(a) for a in albums if isinstance(a, dict)]

    async def album(self, album_id: str) -> tuple[Album, list[Track]]:
        data = await self._call("getAlbum", {"id": album_id})
        root = data.get("album") or {}
        album = Album.from_subsonic(root)
        songs = root.get("song") or []
        if isinstance(songs, dict):
            songs = [songs]
        return album, [Track.from_subsonic(s) for s in songs if isinstance(s, dict)]

    async def playlists(self) -> list[Playlist]:
        data = await self._call("getPlaylists")
        entries = ((data.get("playlists") or {}).get("playlist") or [])
        if isinstance(entries, dict):
            entries = [entries]
        result = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            playlist_id = str(item.get("id", ""))
            result.append(
                Playlist(
                    id=playlist_id,
                    name=str(item.get("name") or "Без названия"),
                    song_count=int(item.get("songCount") or 0),
                    duration=float(item.get("duration") or 0),
                    owner=str(item.get("owner") or ""),
                    comment=str(item.get("comment") or ""),
                    cover_art=item.get("coverArt") or (f"pl-{playlist_id}" if playlist_id else None),
                )
            )
        return result

    async def playlist(self, playlist_id: str) -> tuple[Playlist, list[Track]]:
        data = await self._call("getPlaylist", {"id": playlist_id})
        root = data.get("playlist") or {}
        playlist = Playlist(
            id=str(root.get("id", playlist_id)),
            name=str(root.get("name") or "Плейлист"),
            song_count=int(root.get("songCount") or 0),
            duration=float(root.get("duration") or 0),
            owner=str(root.get("owner") or ""),
            comment=str(root.get("comment") or ""),
            cover_art=root.get("coverArt") or (f"pl-{playlist_id}"),
        )
        entries = root.get("entry") or []
        if isinstance(entries, dict):
            entries = [entries]
        return playlist, [Track.from_subsonic(t) for t in entries if isinstance(t, dict)]

    async def search(self, query: str) -> dict:
        query = (query or "").strip()
        if not query:
            return {"tracks": [], "albums": [], "artists": []}
        data = await self._call(
            "search3",
            {
                "query": query,
                "songCount": 60,
                "songOffset": 0,
                "albumCount": 24,
                "albumOffset": 0,
                "artistCount": 24,
                "artistOffset": 0,
            },
        )
        root = data.get("searchResult3") or {}
        songs = root.get("song") or []
        albums = root.get("album") or []
        artists = root.get("artist") or []
        if isinstance(songs, dict):
            songs = [songs]
        if isinstance(albums, dict):
            albums = [albums]
        if isinstance(artists, dict):
            artists = [artists]
        return {
            "tracks": [Track.from_subsonic(s) for s in songs if isinstance(s, dict)],
            "albums": [Album.from_subsonic(a) for a in albums if isinstance(a, dict)],
            "artists": [
                {
                    "id": str(a.get("id", "")),
                    "name": str(a.get("name") or ""),
                    "album_count": int(a.get("albumCount") or 0),
                    "cover_art": a.get("coverArt"),
                }
                for a in artists
                if isinstance(a, dict)
            ],
        }

    async def cover(self, cover_id: str, size: int = 500) -> tuple[bytes, str]:
        cache_key = hashlib.sha256(f"{self._cover_scope}:{cover_id}:{size}".encode()).hexdigest()
        async with self._cover_locks[int(cache_key[:2],16) % len(self._cover_locks)]:
            return await self._cached_cover(cache_key,cover_id,size)

    async def _cached_cover(self, cache_key: str, cover_id: str, size: int) -> tuple[bytes,str]:
        cache_path = self.cache_dir / cache_key
        if cache_path.exists():
            try:
                cached = await asyncio.to_thread(cache_path.read_bytes)
                if _sniff_image(cached).startswith("image/"):
                    return cached, _sniff_image(cached)
            except OSError:
                pass
        if self._session is None:
            await self.start()
        assert self._session is not None
        query = self._params(self.auth_mode or ("legacy" if self.username else "apiKey"))
        query.update({"id": cover_id, "size": max(1, min(1200, int(size)))})
        url = self.base_url + "/getCoverArt"
        try:
            async with self._session.get(url, params=query, timeout=aiohttp.ClientTimeout(total=20)) as response:
                if response.status != 200:
                    raise _friendly_http_error(response.status, "getCoverArt")
                buf = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(buf)+len(chunk) > 8*1024*1024:
                        raise NextcloudError("Обложка слишком большая")
                    buf.extend(chunk)
                data = bytes(buf)
        except NextcloudError:
            raise
        except Exception as exc:
            raise NextcloudError("Не удалось загрузить обложку", hint=_safe_error_text(exc)) from exc
        content_type = _sniff_image(data)
        if not content_type.startswith("image/"):
            raise NextcloudError("Сервер не вернул изображение")
        def store():
            with tempfile.NamedTemporaryFile(dir=self.cache_dir,delete=False) as tmp:
                tmp.write(data)
            os.replace(tmp.name,cache_path)
        try:
            await asyncio.to_thread(store)
        except OSError:
            pass
        return data, content_type

    async def lyrics(self, track_id: str) -> list[dict]:
        data = await self._call("getLyricsBySongId", {"id": track_id}, timeout=8, try_legacy=False)
        root = data.get("lyricsList")
        layers = root.get("structuredLyrics") if isinstance(root, dict) else None
        for layer in layers if isinstance(layers, list) else ():
            if not isinstance(layer, dict) or layer.get("synced") is not True:
                continue
            lines, offset = layer.get("line"), layer.get("offset", 0)
            if not isinstance(lines, list) or len(lines) > 1500 or type(offset) is not int:
                continue
            rows = []
            for line in lines:
                if isinstance(line, dict) and type(line.get("start")) is int and isinstance(line.get("value"), str):
                    rows.append({"ms": max(0, line["start"] - offset), "text": line["value"][:320]})
            if any(row["text"] for row in rows):
                return sorted(rows, key=lambda row: row["ms"])
        return []

    async def scrobble(self, track_id: str) -> None:
        await self._call("scrobble", {"id": track_id, "submission": "true"}, timeout=6)

    async def open_stream(self, track_id: str, range_header: Optional[str] = None):
        if self._session is None:
            await self.start()
        assert self._session is not None
        query = self._params(self.auth_mode or ("legacy" if self.username else "apiKey"))
        query.update({"id": track_id, "format": "raw", "estimateContentLength": "true"})
        url = self.base_url + "/stream"
        headers = {"Accept-Encoding": "identity"}
        if range_header:
            headers["Range"] = range_header
        try:
            response = await self._session.get(
                url,
                params=query,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=None, connect=5, sock_read=8),
            )
        except Exception as exc:
            raise NextcloudError("Не удалось открыть поток", hint=_safe_error_text(exc)) from exc
        if response.status not in (200, 206):
            error = _friendly_http_error(response.status, "stream")
            response.release()
            raise error
        return response

    def make_stream_token(self, track_id: str, ttl: float = 12 * 3600) -> str:
        payload = json.dumps(
            {"id": track_id, "exp": int(time.time() + ttl), "load": secrets.token_urlsafe(8)},
            separators=(",", ":"),
        ).encode()
        body = base64.urlsafe_b64encode(payload).decode().rstrip("=")
        signature = hmac.new(self.secret, body.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{body}.{signature}"

    def parse_stream_token(self, token: str) -> str:
        try:
            body, signature = token.rsplit(".", 1)
            expected = hmac.new(self.secret, body.encode("ascii"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError
            padded = body + "=" * (-len(body) % 4)
            payload = json.loads(base64.urlsafe_b64decode(padded))
            if int(payload.get("exp", 0)) < time.time():
                raise ValueError
            track_id = str(payload.get("id") or "")
            if not track_id:
                raise ValueError
            return track_id
        except Exception as exc:
            raise NextcloudError("Ссылка на поток недействительна") from exc

    def sanitized(self) -> dict:
        return {
            "configured": self.configured,
            "status": self.status,
            "error": self.last_error,
            "server": self.info.server if self.info else "",
            "version": self.info.version if self.info else "",
            "auth": self.info.auth if self.info else "",
            "username": self.info.username if self.info else self.username,
            "last_check": self.last_check,
        }

    def prune_cache(self, max_bytes: int = 200 * 1024 * 1024, max_files: int = 3000) -> None:
        try:
            files = sorted(
                (p for p in self.cache_dir.iterdir() if p.is_file()),
                key=lambda p: p.stat().st_mtime,
            )
        except OSError:
            return
        total = sum(p.stat().st_size for p in files)
        while files and (total > max_bytes or len(files) > max_files):
            victim = files.pop(0)
            try:
                total -= victim.stat().st_size
                victim.unlink()
            except OSError:
                pass


def redacted_url(base_url: str) -> str:
    """Base URL without query; useful for diagnostics."""
    parts = urlsplit(base_url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
