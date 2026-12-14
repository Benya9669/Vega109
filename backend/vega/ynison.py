"""Opt-in Ynison player. Only the server connects to the account."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import uuid

import aiohttp

from . import __version__
from .yandex import MusicError, Station, catalogue_id

log = logging.getLogger(__name__)
NAME = "Вега-109"
APP = {"app_name": "Vega 109", "app_version": __version__}
REDIRECT = "wss://ynison.music.yandex.ru/redirector.YnisonRedirectService/GetRedirectToYnison"
SERVICE = "/ynison_state.YnisonStateService/PutYnisonState"
DISCONNECTED = "server-paused-on-active-device-disconnecting"


def headers(token: str, device: str, ticket: str = "", session: str = "") -> dict:
    info = {"Ynison-Device-Id": device, "Ynison-Device-Info": json.dumps({**APP, "type": 1})}
    if ticket:
        info.update({"Ynison-Redirect-Ticket": ticket, "Ynison-Session-Id": session})
    return {"Authorization": "OAuth " + token, "Origin": "https://music.yandex.ru",
            "Sec-WebSocket-Protocol": "Bearer, v2, " + json.dumps(info)}


def endpoint(reply: dict) -> tuple[str, str, str, float]:
    host = reply.get("host", "")
    ticket = reply.get("redirect_ticket")
    session = str(reply.get("session_id", ""))
    if (not isinstance(host, str) or len(host) > 253
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)+music\.yandex\.(?:net|ru|com)(?::443)?", host)
            or not isinstance(ticket, str) or not 0 < len(ticket) <= 8192
            or not re.fullmatch(r"-?[0-9]{1,20}", session)):
        raise ValueError("Invalid Ynison redirect")
    ping = (reply.get("keep_alive_params") or {}).get("keep_alive_time_seconds") or 15
    return "wss://" + host + SERVICE, ticket, session, min(45, max(5, float(str(ping).rstrip("s"))))


async def reject_redirect(*args) -> None:
    # Never follow HTTP redirects carrying authorization or the session ticket.
    raise ValueError("Unexpected upgrade redirect")


async def receive(ws) -> dict:
    msg = await ws.receive()
    if msg.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
        raise ConnectionError("Ynison socket closed")
    data = json.loads(msg.data)
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("Ynison rejected the request")
    return data


class Ynison:
    def __init__(self, app):
        self.app = app
        self.lock = asyncio.Lock()
        self.task = None
        self.state = "off"
        self.message = "Выключено"

    def snapshot(self) -> dict:
        return {"enabled": self.app.state.settings.get("ynison") is True,
                "name": NAME, "state": self.state, "message": self.message}

    def report(self, state: str, message: str) -> None:
        if (state, message) != (self.state, self.message):
            self.state, self.message = state, message
            self.app.notify()

    def start(self) -> None:
        if (self.task is None and self.app.config.enabled("yandex")
                and self.app.state.settings.get("ynison") is True and self.app.yandex.scope
                and self.app.ready and not self.app._closing):
            self.report("connecting", "Подключаемся к Яндекс Музыке…")
            self.task = asyncio.create_task(self._run(), name="ynison")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.report("off", "Выключено")

    async def configure(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise MusicError("Выберите состояние Connect")
        if enabled and not self.app.yandex.scope:
            raise MusicError("Войдите в Яндекс Музыку")
        self.app.state.settings["ynison"] = enabled
        self.app.state.touch()
        if enabled:
            self.start()
        else:
            await self.stop()
        self.app.notify()

    async def _run(self) -> None:
        device = hashlib.sha256(("vega-ynison:" + self.app.yandex.scope).encode()).hexdigest()[:32]
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        delay = 2
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trace_configs=[trace],
                                         timeout=aiohttp.ClientTimeout(total=None, sock_connect=8)) as http:
            while True:
                started = time.monotonic()
                link = Receiver(self, device)
                try:
                    self.report("connecting", "Подключаемся к Яндекс Музыке…")
                    await link.run(http, self.app.yandex.token)
                except Exception as exc:
                    # Exceptions may contain headers, server payloads or tickets.
                    log.warning("Ynison — %s (%s)", link.stage, type(exc).__name__)
                    if isinstance(exc, aiohttp.WSServerHandshakeError) and exc.status in (401, 403):
                        self.report("auth", "Яндекс отклонил вход. Переподключите аккаунт.")
                        delay = 60
                    else:
                        if time.monotonic() - started > 90:
                            delay = 2
                        self.report("retry", f"Сбой Connect на этапе «{link.stage}». Повтор через {delay} с.")
                finally:
                    await link.release()
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)


class Receiver:
    """One socket generation. Never claim active playback during registration."""

    def __init__(self, owner: Ynison, device: str):
        self.owner, self.app, self.device = owner, owner.app, device
        self.ws = None
        self.stage = "получение адреса"
        self.registered = self.selected = self.blocked = False
        self.queue = {}
        self.status = {}
        self.revision = None
        self.indices = []
        self.refilled = None
        self.last_command = self.last_volume = self.last_sent = None
        self.volume = self.app.state.settings["volume"]

    def version(self) -> dict:
        return {"device_id": self.device, "version": str(time.time_ns()), "timestamp_ms": "0"}

    def playing_status(self, paused=True, position=0, duration=0) -> dict:
        return {"paused": paused, "progress_ms": str(int(position * 1000)),
                "duration_ms": str(int(duration * 1000)), "playback_speed": 1, "version": self.version()}

    def registration(self) -> dict:
        device = {"info": {**APP, "device_id": self.device, "title": NAME, "type": "WEB"},
                  "capabilities": {"can_be_player": True, "can_be_remote_controller": False,
                                   "volume_granularity": 100},
                  "volume": self.volume / 100,
                  "volume_info": {"volume": self.volume / 100, "version": self.version()}}
        queue = {"current_playable_index": -1, "entity_id": "", "entity_type": "VARIOUS",
                 "playable_list": [], "options": {"repeat_mode": "NONE"}, "from_optional": "",
                 "entity_context": "BASED_ON_ENTITY_BY_DEFAULT", "version": self.version()}
        return {"device": device, "is_currently_active": False,
                "player_state": {"player_queue": queue, "status": self.playing_status()}}

    async def send(self, action: str, data: dict) -> None:
        async with asyncio.timeout(8):
            await self.ws.send_json({"rid": str(uuid.uuid4()), action: data,
                                     "player_action_timestamp_ms": str(int(time.time() * 1000)),
                                     "activity_interception_type": "DO_NOT_INTERCEPT_BY_DEFAULT"})

    async def run(self, http: aiohttp.ClientSession, token: str) -> None:
        async with asyncio.timeout(15):
            async with http.ws_connect(REDIRECT, headers=headers(token, self.device),
                                       max_msg_size=65536) as redirect:
                url, ticket, session, ping = endpoint(await receive(redirect))
            self.stage = "подключение к серверу"
            self.ws = await http.ws_connect(url, headers=headers(token, self.device, ticket, session),
                                            heartbeat=ping, max_msg_size=8 * 1024 * 1024)
        try:
            self.stage = "регистрация Веги"
            await self.send("update_full_state", self.registration())
            async with asyncio.timeout(20):
                while not self.registered:
                    await self.accept(await receive(self.ws))
            self.stage = "обмен с плеером"
            while True:
                # A passive receiver sleeps until the server has news. Keep a single
                # receive outstanding during local playback, even across sync ticks.
                reader = asyncio.create_task(receive(self.ws))
                try:
                    while self.revision is not None and not reader.done():
                        if not (await asyncio.wait([reader], timeout=1))[0]:
                            await self.publish()
                    await self.accept(await reader)
                finally:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
        finally:
            await self.ws.close()

    def owns_queue(self) -> bool:
        app = self.app
        return (self.revision == app.player.revision and self.revision is not None
                and app.active_source == "nextcloud" and not app.inputs.kind
                and app.player.current is not None and app.player.current.source == "yandex")

    async def release(self) -> None:
        if self.revision is not None:
            async with self.app._control_lock:
                if self.owns_queue():
                    self.app.arbiter.user_pause_nextcloud()
                    await self.app.player.pause()
                    self.app.notify()
                self.revision = None
        self.last_sent = None

    async def reject(self, reason: str) -> None:
        await self.release()
        self.blocked = True
        self.owner.report("waiting", reason)
        await self.send("update_playing_status", {"playing_status": self.playing_status()})

    async def accept(self, data: dict) -> None:
        player = data.get("player_state") or {}
        status = player.get("status")
        incoming = player.get("player_queue")
        old_item = self.item()
        if incoming is not None:
            self.queue = incoming
        echo = status is not None and not status.get("version") and all(
            str(status.get(key)) == str(self.status.get(key)) for key in ("paused", "progress_ms", "duration_ms"))
        if status is not None and not echo:
            self.status = status
        author = (self.status.get("version") or {}).get("device_id")
        previous = self.selected
        if "active_device_id_optional" in data:
            self.selected = data["active_device_id_optional"] == self.device
        elif status and author == DISCONNECTED:
            self.selected = False

        me = next((d for d in data.get("devices", []) if d.get("info", {}).get("device_id") == self.device), None)
        first = not self.registered
        if first and (me or self.selected):
            self.registered = True
            self.owner.report("ready", "Устройство зарегистрировано. Выберите «Вега-109» в Яндекс Музыке.")
        if previous != self.selected:
            self.blocked = False
            self.last_command = None
            if not self.selected:
                await self.release()
                self.owner.report("ready", "Готово к подключению")
        if self.selected and self.revision is not None and not self.owns_queue():
            await self.reject("Изменился источник или очередь. Выберите Вегу заново.")

        if me and me.get("volume_info"):
            info = me["volume_info"]
            version = info.get("version") or {}
            level = info.get("volume")
            if (self.selected and previous and version != self.last_volume
                    and version.get("device_id") not in (None, "", self.device)
                    and type(level) in (float, int) and 0 <= level <= 1):
                async with self.app._control_lock:
                    if self.owns_queue():
                        await self.app.set_volume(round(level * 100))
                        self.volume = round(level * 100)  # publish back if capped by max_volume
            self.last_volume = version

        if not self.selected or self.blocked:
            return
        if not self.app.active_dac or not self.app.audio.route_ready:
            await self.reject("Подключите USB-ЦАП и выберите Вегу заново.")
            return
        index = self.queue.get("current_playable_index", 0)
        if not self.queue.get("playable_list") or index == -1:
            await self.release()
            self.owner.report("selected", "Вега выбрана. Запустите трек на телефоне.")
            return
        if not self.status:
            return
        changed = not previous or (incoming is not None and self.item() != old_item)
        command = (self.item(), self.status)
        if changed or (status is not None and not echo):
            # A passive announcement, a looped-back status and a repeated state
            # from an unrelated device must never restart the local player.
            own_queue = (self.queue.get("version") or {}).get("device_id") == self.device
            remote_move = changed and not own_queue
            remote_status = (status is not None or not previous) and author != self.device
            if command != self.last_command and (remote_status or remote_move):
                self.last_command = command
                try:
                    await self.apply(index, reset=changed and not status and previous)
                except Exception as exc:
                    log.warning("Ynison playback command failed (%s)", type(exc).__name__)
                    await self.reject("Не удалось запустить трек. Выберите доступный трек и подключитесь заново.")
                    return
        await self.publish()

    def item(self) -> tuple:
        items = self.queue.get("playable_list") or []
        index = self.queue.get("current_playable_index", 0)
        if type(index) is int and 0 <= index < len(items):
            entry = items[index]
            return index, entry.get("playable_id"), entry.get("playable_type", "TRACK")
        return index, None, None

    def current_index(self) -> int | None:
        i = self.app.player.index
        return self.indices[i] if self.revision is not None and 0 <= i < len(self.indices) else None

    def entries(self, index: int) -> list[tuple[int, str]]:
        items = self.queue.get("playable_list") or []
        if not isinstance(items, list) or type(index) is not int or not 0 <= index < len(items):
            raise MusicError("Пустая очередь")
        order = (self.queue.get("shuffle_optional") or {}).get("playable_indices")
        if not order:
            order = range(len(items))
        elif (not isinstance(order, list) or len(order) != len(items)
              or any(type(i) is not int or not 0 <= i < len(items) for i in order)
              or len(set(order)) != len(order)):
            raise MusicError("Некорректный порядок треков")
        offset = order.index(index)
        result = []
        for i in order[max(0, offset - 4):offset + 36]:
            item = items[i]
            number = catalogue_id(item.get("playable_id"))
            if number and item.get("playable_type", "TRACK") in ("TRACK", 1):
                result.append((i, number))
        return result

    async def apply(self, index: int, *, reset: bool) -> None:
        app, p = self.app, self.app.player
        paused = self.status.get("paused", False)
        if type(paused) is not bool:
            raise MusicError("Неизвестный режим")
        progress = 0 if reset else int(self.status.get("progress_ms", 0))
        position = min(86400, max(0, progress / 1000))
        if paused and self.revision is None:
            self.owner.report("selected", "Вега выбрана. Запустите трек на телефоне.")
            return
        entries = self.entries(index)
        number = dict(entries).get(index)
        if not number:
            raise MusicError("Нужен трек из каталога")
        if index != self.current_index() or app.yandex.resolve(p.current.id) != number:
            if paused:
                await self.release()
                self.owner.report("selected", "На паузе. Запустите трек на телефоне.")
                return
            guard = app.playback_guard()
            station = Station(app.yandex.scope, "", "")
            tracks = await app.yandex.connect_tracks([n for _, n in entries])
            if number not in tracks:
                raise MusicError("Трек недоступен")
            indices = [i for i, n in entries if n in tracks]
            await app.play_tracks([tracks[n] for _, n in entries if n in tracks], indices.index(index),
                                  station=station, guard=guard, start=min(position, tracks[number].duration or position))
            self.revision, self.indices = p.revision, indices
            self.refilled = None
        else:
            async with app._control_lock:
                if not self.owns_queue() or self.current_index() != index:
                    return
                if paused and p.playing:
                    app.arbiter.user_pause_nextcloud()
                    await p.pause()
                if abs(p.position - position) > 1:
                    await p.seek(min(position, p.current.duration or position))
                if not paused and not p.playing:
                    await app._prepare_user_playback()
                    if not await p.play():
                        raise MusicError("Не удалось возобновить воспроизведение")
                app.notify()
        self.owner.report("active", "Управление из Яндекс Музыки")
        self.last_sent = None

    async def refill(self, index: int) -> None:
        """Fetch only the next window of a long playlist, keeping the mpv item intact."""
        app, p = self.app, self.app.player
        if p.shuffle or p.index + 5 < len(self.indices):
            return
        marker = (index, self.queue.get("version"), len(self.queue.get("playable_list", [])))
        if marker == self.refilled:
            return
        self.refilled = marker
        last = self.indices[-1]
        entries = self.entries(index)
        tail = next((i for i, pair in enumerate(entries) if pair[0] == last), None)
        if tail is None:
            return
        following = entries[tail + 1:]
        if not following:
            return
        try:
            tracks = await app.yandex.connect_tracks([number for _, number in following])
        except MusicError:
            log.warning("Ynison queue continuation unavailable")
            return
        async with app._control_lock:
            if not self.owns_queue() or p.shuffle or self.current_index() != index:
                return
            extra = [(i, tracks[n]) for i, n in following if n in tracks]
            if extra:
                before = p.index
                p.extend_station([track for _, track in extra])
                self.indices = self.indices[before - p.index:] + [i for i, _ in extra]
                self.revision = p.revision
                app.notify()

    async def publish(self) -> None:
        if self.revision is None:
            return
        app, p = self.app, self.app.player
        index = self.current_index()
        if not self.owns_queue() or index is None or not app.active_dac or not app.audio.route_ready:
            await self.reject("Воспроизведение переключено. Выберите Вегу заново.")
            return
        items = self.queue.get("playable_list", [])
        if (not 0 <= index < len(items)
                or catalogue_id(items[index].get("playable_id")) != app.yandex.resolve(p.current.id)):
            await self.reject("Изменилась очередь. Выберите Вегу заново.")
            return
        if self.volume != app.state.settings["volume"]:
            self.volume = app.state.settings["volume"]
            await self.send("update_volume_info", {"device_id": self.device, "volume_info": {
                "volume": self.volume / 100, "version": self.version()}})
        now = time.monotonic()
        if self.last_sent:
            previous, playing, pos, stamp = self.last_sent
            elapsed = now - stamp if playing else 0
            if (previous == index and playing == p.playing and elapsed < 12
                    and abs(p.position - pos - elapsed) < 2):
                return
        self.last_sent = index, p.playing, p.position, now
        self.status = self.playing_status(not p.playing, p.position, p.current.duration)
        if index != self.queue.get("current_playable_index", 0):
            self.queue = {**self.queue, "current_playable_index": index, "version": self.version()}
            await self.send("update_player_state", {"player_state": {
                "player_queue": self.queue, "status": self.status}})
        else:
            await self.send("update_playing_status", {"playing_status": self.status})
        if p.playing:
            await self.refill(index)
