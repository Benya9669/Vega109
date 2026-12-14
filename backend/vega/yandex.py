"""Yandex Music via the independently maintained yandex-music client."""
from __future__ import annotations

import asyncio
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


def resolve_stream(api, number: str) -> tuple[str,str]:
    # Only complete, unencrypted streams offered to this account. No previews.
    try:
        response = api.tracks_file_info(number,quality="lossless",codecs=["flac","mp3"],transport="raw")
        info = response.download_info if response else None
        if (info and info.transport == "raw" and not info.key and info.codec in ("flac","mp3")
                and str(info.track_id).split(":")[0] == number):
            return media_url(info.url),info.codec
    except Exception as exc:
        logging.getLogger(__name__).debug("Yandex stream fallback (%s)",type(exc).__name__)
    variants = [v for v in api.tracks_download_info(number) or []
                if v.codec == "mp3" and v.preview is False and v.bitrate_in_kbps > 0]
    for v in sorted(variants,key=lambda x:x.bitrate_in_kbps,reverse=True):
        media_url(v.download_info_url)
        return media_url(v.get_direct_link()),"mp3"
    raise MusicError("Нет полного потока. Проверьте подписку и доступность трека.")


class YandexMusic:
    def __init__(self, path: Path, secret: str):
        self.path = path
        self.secret = secret.encode()
        self.lock = asyncio.Lock()
        self.streams = {}
        self.pending = None
        self.next_poll = self.expires = 0.
        self.api = None
        self.scope = ""
        self.token = ""
        self.uid = ""
        self.art = {}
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

    def resolve(self, song: str) -> str:
        prefix = "ym-"+self.scope[:20]+"-"
        if not self.scope or not song.startswith(prefix):
            raise MusicError("Выберите трек из текущего аккаунта Яндекс Музыки")
        return identifier(song[len(prefix):])

    def stream_path(self, song: str) -> str:
        self.resolve(song)
        token = secrets.token_urlsafe(32)
        self.streams[token] = song
        while len(self.streams)>8:
            del self.streams[next(iter(self.streams))]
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

    async def stream(self, token: str) -> tuple[str,str]:
        async with self.lock:
            number = self.resolve(self.streams.get(token,""))
            return await self._invoke(lambda: resolve_stream(self._session(),number))

    async def login(self, action: str) -> dict:
        async with self.lock:
            if action == "logout":
                atomic_write(self.path,"{}")
                self.api = self.pending = None
                self.token = self.scope = self.uid = self.error = ""
                self.streams.clear()
                self.art.clear()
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

    def _track(self, song) -> dict:
        key = "ym-"+self.scope[:20]+"-"+identifier(catalogue_id(song.id))
        album = song.albums[0] if song.albums else None
        if song.cover_uri:
            self.art[key] = song.cover_uri
            if len(self.art)>512:
                del self.art[next(iter(self.art))]
        return Track(key,str(song.title or "Без названия")[:240],
                     artist=", ".join(a.name for a in song.artists if a.name)[:240],
                     album=str(album.title or "")[:240] if album else "",
                     album_id=str(album.id) if album else None,source="yandex",
                     duration=max(0,(song.duration_ms or 0)/1000),
                     cover_art="ym-art-"+key if song.cover_uri else None).to_json()

    async def cover(self, key: str, size: int) -> bytes:
        async with self.lock:
            number = self.resolve(key)
            uri = self.art.get(key)
            if not uri:
                uri = await self._invoke(lambda:self._session().tracks([number])[0].cover_uri)
        if not uri or not uri.startswith("avatars.yandex.net/"):
            raise MusicError("Нет обложки")
        raw,_ = await podcasts.fetch(media_url("https://"+uri.replace("%%","400x400")))
        return await asyncio.to_thread(thumbnail,raw,size)

    async def browse(self, query: dict) -> dict:
        async with self.lock:
            return await self._invoke(self._browse,query)

    def _browse(self, query: dict) -> dict:
        action = query.get("action")
        page = query.get("page",0)
        if type(page) is not int or not 0 <= page <= 1000:
            raise MusicError("Некорректная страница")
        api = self._session()
        offset = page*50
        if action == "search":
            text = query.get("query")
            if not isinstance(text,str) or not 1<=len(text.strip())<=200:
                raise MusicError("Введите название или исполнителя")
            search = api.search(text.strip(),type_="track",page=page)
            block = search.tracks if search else None
            songs = block.results if block else []
            more = bool(songs and (page+1)*(block.per_page or len(songs)) < block.total)
        elif action == "playlists":
            lists = api.users_playlists_list() or []
            return {"playlists":[{"id":identifier(x.kind),"title":str(x.title or "")[:180]}
                                 for x in lists[offset:offset+50]],"more":len(lists)>offset+50}
        elif action in ("likes","playlist","album"):
            if action == "album":
                album = api.albums_with_tracks(identifier(query.get("id")))
                rows = [song for disc in album.volumes or [] for song in disc]
                songs = rows[offset:offset+50]
            else:
                result = (api.users_likes_tracks() if action=="likes" else
                          api.users_playlists(identifier(query.get("id"))))
                rows = (result.tracks or []) if result else []
                keys = [key for t in rows[offset:offset+50] if t and (key := catalogue_id(t.id))]
                songs = api.tracks(keys) if keys else []
            more = len(rows)>offset+50
        else:
            raise MusicError("Неизвестная команда Яндекс Музыки")
        return {"items":[self._track(t) for t in songs or []
                         if t and catalogue_id(t.id) and t.available is not False],"more":more}
