"""Yandex Music via the independently maintained yandex-music client."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import logging
from pathlib import Path
import re
import secrets
import sys
import time
from urllib.parse import urlsplit

from . import podcasts
from .model import Track
from .remote_media import thumbnail
from .state import atomic_write


class MusicError(ValueError):
    """Only public, credential-free messages may cross the API boundary."""


def client(token: str = ""):
    wheel = Path(__file__).with_name("yandex_music-3.2.3-py3-none-any.whl")
    if wheel.is_file() and str(wheel) not in sys.path:
        sys.path.insert(0,str(wheel))
    try:
        # The third-party client can log method arguments in debug mode.
        logging.getLogger("yandex_music").setLevel(logging.CRITICAL + 1)
        from yandex_music import Client
    except ImportError:
        raise MusicError("Установите выпуск Vega с библиотекой Яндекс Музыки") from None
    instance = Client(token or None)
    instance.request.set_timeout(12)
    return instance


def identifier(value) -> str:
    if not re.fullmatch(r"[0-9]{1,18}",str(value)):
        raise MusicError("Неверный номер записи Яндекс Музыки")
    return str(value)


def catalogue_id(value) -> str | None:
    # Private uploads may use UUIDs. Keep valid tracks on the same page.
    match = re.fullmatch(r"([0-9]{1,18})(?::[0-9]{1,18})?", str(value))
    return match.group(1) if match else None


def media_url(url: str) -> str:
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.port not in (None,443) or not parts.hostname.endswith(
                (".yandex.net",".yandex.ru",".yandex.com",".yandexcloud.net",".yastatic.net"))):
        raise MusicError("Неизвестный адрес потока Яндекс Музыки")
    return url


# Search and tracks() can return different CDN hosts for the same album.
_ARTWORK_PATH = re.compile(
    r"(?:avatars(?:\.mds)?\.yandex\.(?:net|ru|com)|music-avatars\.music\.yandex\.net)/[\w.%/-]+",
    re.ASCII,
)


def artwork_uri(obj) -> str | None:
    """Keep only trusted avatar paths, including playlist mosaics and album art."""
    for item in (obj, *(getattr(obj, "albums", None) or [])):
        cover = getattr(item, "cover", None)
        for uri in (getattr(item, "cover_uri", None), getattr(cover, "uri", None),
                    *(getattr(cover, "items_uri", None) or []), getattr(item, "og_image", None)):
            if not isinstance(uri, str) or len(uri) > 1024:
                continue
            path = uri.strip().removeprefix("https://").removeprefix("//")
            if _ARTWORK_PATH.fullmatch(path):
                return path.replace("%25%25", "%%")
    return None


@dataclass(frozen=True, repr=False)
class Stream:
    url: str
    codec: str
    key: bytes = b""

    def decoder(self, status: int, content_range: str):
        if not self.key:
            return None
        # FileDownloadInfo uses AES-CTR. Start at the CDN's actual byte offset,
        # including a non-aligned seek, without buffering a track on the board.
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        offset = 0
        if status == 206:
            match = re.fullmatch(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18}|\*)", content_range)
            if not match or int(match[1]) > int(match[2]):
                raise MusicError("Неверная позиция в потоке")
            offset = int(match[1])
        blocks, skip = divmod(offset, 16)
        ctx = Cipher(algorithms.AES(self.key), modes.CTR(blocks.to_bytes(16, "big"))).decryptor()
        ctx.update(bytes(skip))
        return ctx


def resolve_stream(api, number: str) -> Stream:
    fallback = None
    for transport in ("raw", "encraw"):
        try:
            if transport == "encraw":
                import cryptography.hazmat.primitives.ciphers  # optional on older systems
            response = api.tracks_file_info(number, quality="lossless",
                                            codecs=["flac", "flac-mp4", "mp3"], transport=transport)
            info = response.download_info if response else None
            if (not info or info.transport != transport or catalogue_id(info.track_id) != number
                    or getattr(info, "preview", False)):
                continue
            if transport == "raw" and info.key:
                continue
            if transport == "encraw" and not re.fullmatch("[0-9a-fA-F]{32}", info.key or ""):
                continue
            if info.codec in ("flac", "flac-mp4"):
                return Stream(media_url(info.url), info.codec, bytes.fromhex(info.key or ""))
            if info.codec == "mp3" and transport == "raw":
                fallback = Stream(media_url(info.url), "mp3")
        except Exception as exc:
            logging.getLogger(__name__).debug("Yandex stream fallback (%s)",type(exc).__name__)
            if isinstance(exc, TimeoutError) or type(exc).__name__ in ("TimedOut", "UnauthorizedError"):
                break
    if fallback:
        return fallback
    variants = [v for v in api.tracks_download_info(number) or []
                if v.codec == "mp3" and v.preview is False and v.bitrate_in_kbps > 0]
    for v in sorted(variants,key=lambda x:x.bitrate_in_kbps,reverse=True):
        media_url(v.download_info_url)
        return Stream(media_url(v.get_direct_link()), "mp3")
    raise MusicError("Нет полного потока. Проверьте подписку и доступность трека.")


@dataclass
class Station:
    scope: str
    seed: str
    title: str
    session: str = ""
    batches: dict[str, str] = field(default_factory=dict)
    revision: int = -1
    last: Track | None = None
    position: float = 0
    retry: float = 0
    started: bool = False
    continuation: dict | None = None


class YandexMusic:
    def __init__(self, path: Path, secret: str):
        self.path = path
        self.secret = secret.encode()
        self.lock = asyncio.Lock()
        self.streams = {}
        self.variants: dict[str, Stream] = {}
        self.pending = None
        self.next_poll = self.expires = 0.
        self.api = None
        self.scope = ""
        self.token = ""
        self.uid = ""
        self.art = {}
        self.likes = None
        self.likes_until = 0.
        self.station: Station | None = None
        self.stations = {}
        self.error = ""
        if path.is_file():
            try:
                data = json.loads(path.read_text("utf8"))
                if data:
                    self._bind(data["uid"],data["token"])
            except (OSError,ValueError,TypeError,KeyError):
                self.error = "Повторите вход в Яндекс Музыку"

    def _bind(self, uid, token):
        if not isinstance(token,str) or not token or len(token)>4096:
            raise MusicError("Не удалось сохранить вход")
        self.uid, self.token = identifier(uid),token
        self.scope = hmac.new(self.secret,("yandex:"+self.uid).encode(),hashlib.sha256).hexdigest()

    def status(self) -> dict:
        return {"configured":bool(self.scope),"error":self.error}

    def snapshot(self, revision: int) -> dict:
        active = self.station and self.station.revision == revision and self.station.seed
        return {**self.status(), "wave": self.station.title if active else ""}

    def resolve(self, song: str) -> str:
        prefix = "ym-"+self.scope[:20]+"-"
        if not self.scope or not isinstance(song, str) or not song.startswith(prefix):
            raise MusicError("Выберите трек из текущего аккаунта Яндекс Музыки")
        return identifier(song[len(prefix):])

    def stream_path(self, song: str) -> str:
        self.resolve(song)
        token = secrets.token_urlsafe(32)
        self.streams[token] = song
        while len(self.streams)>8:
            old = next(iter(self.streams))
            del self.streams[old]
            self.variants.pop(old, None)
        return "/internal/yandex/"+token

    def _session(self):
        if not self.token:
            raise MusicError("Войдите в Яндекс Музыку")
        if self.api is None:
            self.api = client(self.token)
            self.api.account_uid = int(self.uid)
        return self.api

    async def _invoke(self, fn, *args):
        try:
            result = await asyncio.to_thread(fn,*args)
            self.error = ""
            return result
        except MusicError as exc:
            self.error = str(exc)
            raise
        except Exception as exc:
            self.error = ("Сессия истекла. Выйдите и войдите в Яндекс Музыку заново."
                          if type(exc).__name__ == "UnauthorizedError" else
                          "Яндекс Музыка не ответила. Проверьте подключение и доступ к подписке.")
            raise MusicError(self.error) from None

    async def stream(self, token: str) -> Stream:
        # A slow catalogue/feedback request must not stall mpv on track changes.
        song = self.streams.get(token, "")
        number = self.resolve(song)
        if token in self.variants:
            return self.variants[token]
        if self.lock.locked():
            credential = self.token
            result = await self._invoke(lambda: resolve_stream(client(credential), number))
        else:
            async with self.lock:
                result = await self._invoke(lambda: resolve_stream(self._session(), number))
        if self.streams.get(token) != song:
            raise MusicError("Сессия воспроизведения завершена")
        # All Range requests for one mpv ticket must refer to the same file.
        return self.variants.setdefault(token, result)

    async def login(self, action: str) -> dict:
        async with self.lock:
            if action == "logout":
                atomic_write(self.path,"{}")
                self.api = self.pending = None
                self.token = self.scope = self.uid = self.error = ""
                self.streams.clear()
                self.variants.clear()
                self.art.clear()
                self.stations.clear()
                self.likes = self.station = None
                return self.status()
            if self.scope:
                return self.status()
            if action == "begin":
                if self.pending and time.monotonic() < self.expires:
                    return self._challenge()
                code = await self._invoke(lambda: client().request_device_code(device_name="Vega 109"))
                host = urlsplit(code.verification_url)
                if (host.scheme!="https" or host.hostname not in ("ya.ru","yandex.ru","yandex.com",
                        "passport.yandex.ru","passport.yandex.com","oauth.yandex.ru","oauth.yandex.com")
                        or host.port not in (None,443) or host.username is not None or not re.fullmatch(r"[A-Za-z0-9-]{4,24}",code.user_code)):
                    raise MusicError("Не удалось проверить адрес входа Яндекса")
                self.pending = code
                self.expires = time.monotonic()+min(1800,code.expires_in)
                self.next_poll = time.monotonic()+max(3,code.interval)
                return self._challenge()
            if action != "finish" or not self.pending or time.monotonic() >= self.expires:
                self.pending = None
                raise MusicError("Код истёк. Запросите новый код входа.")
            if time.monotonic() < self.next_poll:
                return self._challenge()
            code = self.pending
            self.next_poll = time.monotonic()+max(3,code.interval)
            result = await self._invoke(lambda: client().poll_device_token(code.device_code))
            if not result:
                return self._challenge()
            api = await self._invoke(lambda: client(result.access_token).init())
            uid = identifier(api.account_uid)
            atomic_write(self.path,json.dumps({"uid":uid,"token":result.access_token}))
            self._bind(uid,result.access_token)
            self.api, self.pending = api,None
            return self.status()

    def _challenge(self) -> dict:
        return {"configured":False,"code":self.pending.user_code,"url":self.pending.verification_url,
                "interval":max(3,self.pending.interval)}

    def _remember_art(self, key: str, uri: str) -> None:
        self.art[key] = uri
        if len(self.art) > 512:
            del self.art[next(iter(self.art))]

    def _track(self, song) -> dict:
        key = "ym-"+self.scope[:20]+"-"+identifier(catalogue_id(song.id))
        album = song.albums[0] if song.albums else None
        artwork = artwork_uri(song)
        if artwork:
            self._remember_art(key, artwork)
        return Track(key,str(song.title or "Без названия")[:240],
                     artist=", ".join(a.name for a in song.artists if a.name)[:240],
                     album=str(album.title or "")[:240] if album else "",
                     album_id=catalogue_id(album.id) if album else None,source="yandex",
                     artist_id=catalogue_id(getattr(song.artists[0],"id",None)) if song.artists else None,
                     duration=max(0,(song.duration_ms or 0)/1000),
                     cover_art="ym-art-"+key if artwork else None).to_json()

    async def connect_tracks(self, numbers: list[str]) -> dict[str, Track]:
        if not 0 < len(numbers) <= 40 or any(catalogue_id(n) != n or not n for n in numbers):
            raise MusicError("Некорректные треки Connect")
        async with self.lock:
            songs = await self._invoke(lambda: self._session().tracks(list(dict.fromkeys(numbers))))
            return {catalogue_id(song.id): Track.from_json(self._track(song))
                    for song in songs if song and catalogue_id(song.id) in numbers
                    and getattr(song, "available", True) is not False}

    async def cover(self, key: str, size: int) -> bytes:
        uri = self.art.get(key)
        if not uri and not key.startswith("card-"):
            async with self.lock:
                number = self.resolve(key)
                uri = self.art.get(key) or await self._invoke(
                    lambda: artwork_uri(next(iter(self._session().tracks([number]) or []), None)))
                if uri:
                    self._remember_art(key, uri)
        if not uri:
            raise MusicError("Нет обложки")
        primary = "200x200" if size <= 200 else "600x600"
        for resolution in (primary, "400x400"):
            try:
                url = media_url("https://" + uri.replace("%%", resolution))
                raw, _ = await podcasts.fetch(url)
                return await asyncio.to_thread(thumbnail, raw, size)
            except Exception as exc:
                logging.getLogger(__name__).debug("Yandex artwork %s (%s)", resolution, type(exc).__name__)
                if "%%" not in uri:
                    break
        raise MusicError("Обложка Яндекс Музыки недоступна")

    async def browse(self, query: dict) -> dict:
        async with self.lock:
            return await self._invoke(self._browse,query)

    @staticmethod
    def _owner(obj):
        return getattr(obj, "uid", None) or getattr(getattr(obj, "owner", None), "uid", None)

    def _card(self, obj, kind: str) -> dict:
        playlist = kind == "playlist"
        key = identifier(obj.kind if playlist else obj.id)
        title = obj.name if kind == "artist" else obj.title
        owner = getattr(obj, "owner", None)
        uid = self._owner(obj)
        if playlist and uid and str(uid) != self.uid:
            key = identifier(uid) + ":" + key
        artist = ", ".join(a.name for a in getattr(obj, "artists", []) or [] if a.name)
        subtitle = artist or getattr(owner, "name", "") or ""
        count = getattr(obj, "track_count", None)
        if count is not None:
            subtitle = (subtitle + " · " if subtitle else "") + f"Треков {count}"
        uri = artwork_uri(obj)
        art = None
        if uri:
            token = "card-" + hashlib.sha256((self.scope + uri).encode()).hexdigest()[:32]
            self._remember_art(token, uri)
            art = "ym-art-" + token
        return {"id": key, "kind": kind, "title": str(title or "Без названия")[:180],
                "subtitle": subtitle[:200], "cover_art": art}

    def _liked(self, api):
        if self.likes is None or time.monotonic() >= self.likes_until:
            result = api.users_likes_tracks()
            self.likes = [key for t in (result.tracks or [] if result else [])
                          if t and (key := catalogue_id(t.id))]
            self.likes_until = time.monotonic() + 60
        return self.likes

    def _edit(self, api, action, query):
        if action == "create":
            title = query.get("title")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100:
                raise MusicError("Введите название плейлиста")
            result = api.users_playlists_create(title.strip(), visibility="private")
            if not result:
                raise MusicError("Не удалось создать плейлист")
            return self._card(result, "playlist")
        song = self.resolve(query.get("song") or "")
        if action in ("like", "unlike"):
            method = api.users_likes_tracks_add if action == "like" else api.users_likes_tracks_remove
            if not method(song):
                raise MusicError("Не удалось изменить отметку")
            self.likes = None
            return {"liked": action == "like"}
        key = identifier(query.get("id"))
        playlist = api.users_playlists(key)
        if not playlist or str(self._owner(playlist)) != self.uid:
            raise MusicError("Можно менять только свои плейлисты")
        if action == "insert":
            result = api.users_playlists_insert_track(key, song, identifier(query.get("album")),
                                                     at=0, revision=playlist.revision)
        else:
            index = query.get("index")
            if (type(index) is not int or not 0 <= index < len(playlist.tracks or [])
                    or playlist.revision != query.get("revision")
                    or catalogue_id(playlist.tracks[index].id) != song):
                raise MusicError("Список изменился. Откройте его заново.")
            result = api.users_playlists_delete_track(key, index, index+1, revision=playlist.revision)
        if not result:
            raise MusicError("Не удалось изменить плейлист")
        return {"ok": True}

    def _browse(self, query: dict) -> dict:
        action = query.get("action")
        page = query.get("page", 0)
        if type(page) is not int or not 0 <= page <= 1000:
            raise MusicError("Некорректная страница")
        api = self._session()
        if action == "stations":
            names = {"genre":"Жанры", "micro-genre":"Поджанры", "mood":"Настроение",
                     "activity":"Занятия", "epoch":"Эпохи", "local":"По странам"}
            stations = {}
            for entry in api.rotor_stations_list(language="ru") or []:
                s = entry.station
                if s and s.id and s.id.type in names and s.name and s.id.tag:
                    code = f"{s.id.type}:{s.id.tag}"
                    stations[code] = {"id":code, "title":str(s.name)[:90], "group":names[s.id.type]}
            self.stations = stations
            return {"stations":list(stations.values())}
        if action in ("create", "like", "unlike", "insert", "remove"):
            return self._edit(api, action, query)
        offset = page * 50
        key = query.get("id")
        extra = {}
        if action == "search":
            text = query.get("query")
            kind = query.get("kind", "track")
            if kind not in ("track", "artist", "album", "playlist"):
                raise MusicError("Выберите раздел поиска")
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 200:
                raise MusicError("Введите название или исполнителя")
            search = api.search(text.strip(), type_=kind, page=page)
            block = getattr(search, kind+"s", None)
            songs = block.results if block else []
            more = bool(songs and (page+1)*(block.per_page or len(songs)) < block.total)
            if kind != "track":
                return {"cards": [self._card(x, kind) for x in songs or [] if x], "more": more}
        elif action in ("playlists", "saved", "albums", "artists"):
            if action == "playlists":
                rows = api.users_playlists_list() or []
                kind = "playlist"
            else:
                kind = {"saved": "playlist", "albums": "album", "artists": "artist"}[action]
                likes = getattr(api, "users_likes_"+kind+"s")() or []
                rows = [getattr(x, kind, None) for x in likes]
            cards = [self._card(x, kind) for x in rows[offset:offset+50] if x]
            return {"playlists" if action == "playlists" else "cards": cards, "more": len(rows)>offset+50}
        elif action in ("artist", "discography"):
            if action == "discography":
                result = api.artists_direct_albums(identifier(key), page=page, page_size=50)
                albums = result.albums or []
                return {"cards": [self._card(x, "album") for x in albums], "more": len(albums)==50}
            result = api.artists_tracks(identifier(key), page=page, page_size=50)
            songs = result.tracks or []
            more = len(songs)==50
        elif action in ("likes", "playlist", "album", "chart"):
            if action == "album":
                album = api.albums_with_tracks(identifier(key))
                rows = [song for disc in album.volumes or [] for song in disc]
                songs = rows[offset:offset+50]
            elif action == "likes":
                rows = self._liked(api)
                keys = rows[offset:offset+50]
                songs = api.tracks(keys) if keys else []
            else:
                if action == "chart":
                    result = api.chart().chart
                elif ":" in str(key):
                    uid, number = str(key).split(":", 1)
                    result = api.users_playlists(identifier(number), user_id=identifier(uid))
                else:
                    result = api.users_playlists(identifier(key))
                rows = (result.tracks or []) if result else []
                page_rows = rows[offset:offset+50]
                keys = [k for t in page_rows if t and (k := catalogue_id(t.id))]
                if all(t and getattr(t, "track", None) for t in page_rows):
                    songs = [t.track for t in page_rows]
                else:
                    found = {catalogue_id(t.id): t for t in api.tracks(keys) or [] if t} if keys else {}
                    songs = [found.get(catalogue_id(t.id)) if t else None for t in page_rows]
                if action == "playlist" and str(self._owner(result)) == self.uid and ":" not in str(key):
                    extra["revision"] = result.revision
            more = len(rows)>offset+50
        else:
            raise MusicError("Неизвестная команда Яндекс Музыки")
        items = []
        for i, t in enumerate(songs or []):
            if t and catalogue_id(t.id) and t.available is not False:
                item = self._track(t)
                if "revision" in extra:
                    item["playlist_index"] = offset+i
                items.append(item)
        return {"items": items, "more": more, **extra}

    async def liked_ids(self) -> dict:
        async with self.lock:
            ids = await self._invoke(lambda: self._liked(self._session()))
            return {"ids": ["ym-"+self.scope[:20]+"-"+key for key in ids]}

    async def start_station(self, query: dict) -> tuple[Station, list[Track]]:
        async with self.lock:
            seed = "user:onyourwave"
            title = "Моя волна"
            if query.get("station"):
                choice = self.stations.get(str(query["station"]))
                if not choice:
                    raise MusicError("Выберите станцию из списка заново")
                seed, title = choice["id"], choice["title"]
            elif query.get("song"):
                seed = "track:" + self.resolve(query["song"])
                title = "Волна по треку"
            elif query.get("artist"):
                seed = "artist:" + identifier(query["artist"])
                title = "Волна исполнителя"
            station = Station(self.scope, seed, title)
            tracks = await self._invoke(self._batch, station, [])
            return station, tracks

    def _batch(self, station, recent):
        api = self._session()
        if station.session:
            batch = api.rotor_session_tracks(station.session, queue=recent)
        else:
            batch = None
        if not batch or getattr(batch, "unknown_session", False) or getattr(batch, "terminated", False):
            batch = api.rotor_session_new([station.seed], queue=recent, include_tracks_in_response=True)
            if not batch or not batch.radio_session_id:
                raise MusicError("Не удалось запустить волну. Проверьте подписку.")
            station.session = batch.radio_session_id
            station.started = False
        if not batch.sequence:
            batch = api.rotor_session_tracks(station.session, queue=recent)
        if getattr(batch, "pumpkin", False):
            raise MusicError("Волна требует активной подписки Яндекс Музыки")
        seen = set(recent)
        tracks = []
        for entry in batch.sequence or [] if batch else []:
            song = entry.track
            number = catalogue_id(song.id) if song else None
            if not number or number in seen or song.available is False:
                continue
            seen.add(number)
            track = Track.from_json(self._track(song))
            station.batches[track.id] = batch.batch_id
            tracks.append(track)
        if not tracks:
            raise MusicError("Волна не вернула новых треков. Повторите позже.")
        while len(station.batches) > 150:
            del station.batches[next(iter(station.batches))]
        return tracks

    async def refill(self, station: Station, queue: list[Track]) -> list[Track]:
        async with self.lock:
            if station is not self.station or self.scope != station.scope:
                return []
            if station.continuation:
                page = await self._invoke(self._browse, station.continuation)
                if page["more"]:
                    station.continuation["page"] += 1
                else:
                    station.continuation = None
                return [Track.from_json(x) for x in page["items"]]
            recent = [self.resolve(t.id) for t in queue[-40:]]
            return await self._invoke(self._batch, station, recent)

    async def feedback(self, station: Station, previous: Track | None, seconds: float, song: Track):
        async with self.lock:
            if station is not self.station or self.scope != station.scope:
                return
            api = self._session()
            def send():
                session = station.session
                batch = station.batches.get(song.id)
                if not station.started:
                    api.rotor_session_feedback_radio_started(session, batch_id=batch, timeout=3)
                    station.started = True
                elif previous:
                    finished = previous.duration and seconds >= previous.duration - 2
                    report = (api.rotor_session_feedback_track_finished if finished
                              else api.rotor_session_feedback_skip)
                    report(session, self.resolve(previous.id), seconds, batch_id=station.batches.get(previous.id), timeout=3)
                api.rotor_session_feedback_track_started(session, self.resolve(song.id), batch_id=batch, timeout=3)
            try:
                await asyncio.to_thread(send)
            except Exception as exc:
                logging.getLogger(__name__).debug("Yandex feedback failed (%s)", type(exc).__name__)
