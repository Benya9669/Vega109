from __future__ import annotations

import asyncio
import copy
import logging
import os
import platform
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import __version__, features, hifi, probe, webdav
from .oled import Display
from .radio_directory import Directory
from .podcasts import Podcasts
from .ynison import Ynison
from .yandex import MusicError, Station, YandexMusic
from .inputs import Inputs, station
from .listening import Listening, alarm_time, claim_alarm
from .audio import EQ_SINK, EQ_FREQS, EQ_GAIN_MAX, EQ_GAIN_MIN, FORMAT_ALSA, RATES, PipeWireAudio
from .auth import AuthManager
from .bluetooth import BluetoothService
from .bt_art import CoverArt, ObexClient
from .bt_codec import CodecPolicy
from .devices import Selection, live_mode_label, select_dac
from .model import Track, UsbDac
from .meter import OutputMeter
from .collection import Collection
from .health import BluetoothWatchdog, PcmWatchdog, health_lines, signal_details, system_health
from .nextcloud import NextcloudClient, NextcloudError, normalize_url, redacted_url
from .player import PlaybackEngine
from .smb import SmbError, SmbLibrary
from .usb import UsbLibrary
from .sources import ArbitrationInput, SourceArbiter
from .state import StateStore, redact

log = logging.getLogger("vega")


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int = 400, *, hint: str = "", code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.hint = hint
        self.code = code


@dataclass
class AppConfig:
    state_dir: str
    cache_dir: str
    web_dir: str
    host: str = "0.0.0.0"
    port: int = 8080
    mpv_socket: str = ""
    bt_name: str = "VEGA-109 BT"
    smb_mount: str = "/mnt/vega-smb"
    smb_status: str = "/run/vega-smb/status.json"
    modules: frozenset[str] | None = None

    disabled: frozenset[str] = frozenset()
    spotify: bool = False
    room: str = ""

    def installed(self, name: str) -> bool:
        if name == "convolution":
            return bool(self.room)
        if name == "spotify":
            return self.spotify
        return name in features.CORE or self.modules is None or name in self.modules

    def enabled(self, name: str) -> bool:
        if name == "ldac" and not self.enabled("bluetooth"):
            return False
        return self.installed(name) and name not in self.disabled

    @classmethod
    def from_env(cls) -> "AppConfig":
        runtime = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
        socket_path = os.environ.get("VEGA_MPV_SOCKET") or os.path.join(
            runtime, "vega", "mpv.sock"
        )
        return cls(
            state_dir=os.environ.get("VEGA_STATE_DIR", "/var/lib/vega"),
            cache_dir=os.environ.get("VEGA_CACHE_DIR", "/var/cache/vega"),
            web_dir=os.environ.get("VEGA_WEB_DIR", "/usr/share/vega/www"),
            host=os.environ.get("VEGA_HOST", "0.0.0.0"),
            port=int(os.environ.get("VEGA_PORT", "8080")),
            mpv_socket=socket_path,
            bt_name=os.environ.get("VEGA_BT_NAME", "VEGA-109 BT"),
            smb_mount=os.environ.get("VEGA_SMB_MOUNT", "/mnt/vega-smb"),
            smb_status=os.environ.get("VEGA_SMB_STATUS", "/run/vega-smb/status.json"),
            disabled=frozenset(filter(None, os.environ.get("VEGA_DISABLED", "").split(","))),
            spotify=bool(shutil.which("librespot")),
            room=hifi.room_impulse(),
            modules=(frozenset(os.environ["VEGA_MODULES"].split(","))
                     if "VEGA_MODULES" in os.environ else None),
        )


class VegaApp:
    def __init__(self, config: AppConfig):
        self.config = config
        self.display = Display.configured(config.web_dir) if config.enabled("oled") else None
        Path(config.cache_dir).mkdir(parents=True, exist_ok=True)
        self.state = StateStore(config.state_dir)
        self.state.load()
        settings = self.state.settings
        if not settings.get("bt_name"):
            settings["bt_name"] = config.bt_name
        self.inputs = Inputs(Path(config.cache_dir))
        for receiver in ("airplay", "dlna", "spotify", "radio"):
            if not config.enabled(receiver):
                self.inputs.available[receiver] = False
        self.radio_directory = Directory()
        self.yandex = YandexMusic(self.state.dir/"yandex.json",self.state.secret)
        self.ynison = Ynison(self)
        self.podcasts = Podcasts(self.state.dir / "podcasts.sqlite3")
        self.listening = Listening()
        self._submissions: set[asyncio.Task] = set()
        self.alarm_status = self.scrobble_status = ""
        self.auth = AuthManager(self.state)
        self.audio = PipeWireAudio(self.state, config.cache_dir)
        if config.enabled("convolution"):
            self.audio.room = config.room
        self.codec_policy = CodecPolicy(self.state.dir, self.audio.runner)
        self.usb = UsbLibrary()
        self._dav_lock = asyncio.Lock()
        try:
            dav = webdav.settings(settings["webdav"], {}) if config.enabled("webdav") and settings.get("webdav") else {}
        except (webdav.DavError, AttributeError):
            log.warning("Invalid WebDAV configuration, library inactive")
            dav = {}
        self.webdav = webdav.DavLibrary(dav, self.state.secret)
        self._usb_check = 0.0
        self.smb = SmbLibrary(
            self.state,
            enabled=config.enabled("smb"),
            mount_path=config.smb_mount,
            status_path=config.smb_status,
            cache_dir=os.path.join(config.cache_dir, "smb"),
        )
        self.player = PlaybackEngine(
            self.state,
            config.mpv_socket,
            self._stream_url,
            on_change=self.notify,
            before_play=self.audio.use_source,
            check_usb=self.check_usb,
        )
        self.bt_art = CoverArt(ObexClient(Path(config.cache_dir)))
        self.bluetooth = BluetoothService(self.state, artwork=self.bt_art)
        self.arbiter = SourceArbiter()
        self.arbiter.mode = str(settings.get("source_mode", "auto"))
        if self.arbiter.mode == "bluetooth" and not config.enabled("bluetooth"):
            self.arbiter.mode = "auto"
        self.nextcloud: Optional[NextcloudClient] = None
        self.nextcloud_error: Optional[str] = None
        self.active_dac: Optional[UsbDac] = None
        self.preferred_missing = False
        self.active_source = "none"
        self.route_error: Optional[str] = None
        self.ready = False
        self.started_at = time.time()
        self._audio_initialized = False
        self._previous_uids: set[str] = set()
        self._silent_ready = False
        self._output_sig: Optional[tuple] = None
        self._bt_muted: Optional[bool] = None
        self._bt_mute_targets: dict[int, str] = {}
        self._bt_mute_retry_at = 0.0
        self._bt_route_sig: Optional[tuple] = None
        self._bt_streaming = False
        self._bt_sig = ""
        self.meter = OutputMeter(self._meter_sink)
        self.eq_meter = OutputMeter(lambda: EQ_SINK if self.audio.eq_active and self._meter_sink() else None)
        self._signal_lock = asyncio.Lock()
        self._last_signal: dict | None = None
        self.collection = Collection(self.state.dir / "collection.sqlite")
        self.index_due: dict[str, float] = {}
        self._next_index_check = 0.0
        self._index_task: asyncio.Task | None = None
        self.index_status = ""
        self._last_song: Track | None = None
        self._station_task: asyncio.Task | None = None
        self._mpv_retry = 0.0
        self.watchdog = BluetoothWatchdog()
        self.output_watchdog = BluetoothWatchdog()
        self.link_watchdog = BluetoothWatchdog()
        self._bt_observed_route: tuple | None = None
        self.pcm_watchdog = PcmWatchdog()
        self.service_states: dict[str, str] = {}
        self._health_task: asyncio.Task | None = None
        self._bt_recovery_task: asyncio.Task | None = None
        self._bt_manual = 0
        self._bt_user_revision = 0
        self._bt_startup_at = time.monotonic() + 2
        self._bt_startup_deadline = self._bt_startup_at + 45
        self._bt_fault = False
        self.sleep_until = 0.0
        self._control_lock = asyncio.Lock()
        self._audio_lock = asyncio.Lock()
        self._testing = False
        self._services_task: asyncio.Task | None = None
        self._source_task: asyncio.Task | None = None
        self._probe_task: asyncio.Task | None = None
        self._broadcast_task: asyncio.Task | None = None
        self._dirty = asyncio.Event()
        self._subscribers: set[asyncio.Queue] = set()
        self._last_payload = ""
        self._last_nextcloud_status = ""
        self._closing = False
        self._session: Any = None

    # ------------------------------------------------------------------ lifecycle
    async def start_services(self) -> None:
        try:
            await self._configure_nextcloud()
            if self.nextcloud:
                await self.nextcloud.start()
                self.nextcloud.prune_cache()
            self._broadcast_task = asyncio.create_task(self._broadcast_loop(), name="sse-broadcast")
            if self.config.enabled("smb"):
                await self.smb.start(self.notify)
            if self.config.enabled("usb"):
                await self.usb.refresh()
            await self.audio.start(self.on_audio_refresh)
            # mpv must follow the PipeWire default sink rather than a
            # snapshot node name: the chosen DAC can change later.
            await self.player.start()
            if self.config.enabled("bluetooth"):
                await self.bluetooth.start()
            await self._source_tick(force=True)
            self._health_task = asyncio.create_task(self._audio_health_loop(), name="audio-health")
            self._source_task = asyncio.create_task(self._source_loop(), name="source-loop")
            self._probe_task = asyncio.create_task(self._probe_loop(), name="nextcloud-probe")
            if self.nextcloud:
                asyncio.create_task(self._probe_nextcloud(notify=True), name="nc-first-probe")
            self.ready = True
            self.ynison.start()
            self.notify()
            log.info("Vega services started")
        except Exception as exc:
            log.exception("Vega service startup failed: %s", redact(exc))
            self.ready = False
            self.notify()

    async def stop(self) -> None:
        self._closing = True
        await self.ynison.stop()
        for task in (self._station_task, self._health_task, self._source_task, self._probe_task, self._broadcast_task, self._bt_recovery_task, self._index_task):
            if task:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        for submission in tuple(self._submissions):
            submission.cancel()
        await asyncio.gather(*self._submissions, return_exceptions=True)
        await self.inputs.stop()
        if self.display:
            await self.display.stop()
        await self.eq_meter.close()
        await self.meter.close()
        await self.bluetooth.stop()
        await self.smb.stop()
        await self.player.stop()
        await self.audio.stop()
        if self.nextcloud:
            await self.nextcloud.close()
        await self.state.close()

    # ------------------------------------------------------------------ nextcloud
    async def _configure_nextcloud(self) -> None:
        settings = self.state.settings.get("nextcloud", {})
        url = str(settings.get("url") or "")
        key = str(settings.get("api_key") or "")
        username = str(settings.get("username") or "")
        if self.nextcloud:
            await self.nextcloud.close()
            self.nextcloud = None
        self.nextcloud_error = None
        if not self.config.enabled("nextcloud") or not url or not key:
            return
        try:
            client = NextcloudClient(
                url,
                key,
                username,
                cache_dir=os.path.join(self.config.cache_dir, "covers"),
                secret=self.state.secret,
            )
            await client.start()
            self.nextcloud = client
        except (NextcloudError, ValueError) as exc:
            self.nextcloud_error = redact(exc)
            log.warning("Nextcloud configuration invalid: %s", self.nextcloud_error)

    async def _probe_loop(self) -> None:
        while True:
            await asyncio.sleep(45)
            if self.nextcloud:
                await self._probe_nextcloud(notify=True)

    async def _probe_nextcloud(self, *, notify: bool = False) -> None:
        if not self.nextcloud:
            return
        before = self.nextcloud.status
        await self.nextcloud.check()
        if notify and before != self.nextcloud.status:
            self.notify()
            self._last_nextcloud_status = self.nextcloud.status

    async def _stream_url(self, track: Track) -> str:
        if track.source in features.LABELS and not self.config.enabled(track.source):
            raise ApiError("Источник отключён в разделе «Модули»", 409)
        if track.source == "yandex":
            return f"http://127.0.0.1:{self.config.port}{self.yandex.stream_path(track.id)}"
        if track.source == "webdav":
            path = self.webdav.stream_path(track.id)
            return f"http://127.0.0.1:{self.config.port}{path}"
        if track.source == "podcast":
            path = await self.podcasts.stream_path(track.id)
            return f"http://127.0.0.1:{self.config.port}{path}"
        if track.source in ("smb", "usb"):
            library = self.usb if track.source == "usb" else self.smb
            return await library.file_uri(track.id, track=track)
        if track.source != "nextcloud":
            raise ApiError("Неизвестный источник")
        if not self.nextcloud:
            raise NextcloudError("Nextcloud не настроен")
        token = self.nextcloud.make_stream_token(track.id)
        port = self.config.port
        return f"http://127.0.0.1:{port}/internal/stream/{token}"

    async def update_nextcloud(self, url: str, api_key: str, username: str) -> dict:
        try:
            normalized = normalize_url(url)
        except NextcloudError as exc:
            raise ApiError(exc.message, 400, hint=exc.hint) from exc
        if not (api_key or "").strip():
            raise ApiError("Укажите API-ключ Music", 400)
        settings = self.state.settings["nextcloud"]
        if (settings["url"], settings["api_key"], settings["username"]) != (
                normalized, api_key.strip(), (username or "").strip()):
            self.state.settings["scrobble"] = False
            self.listening = Listening()
        settings["url"] = normalized
        settings["api_key"] = api_key.strip()
        settings["username"] = (username or "").strip()
        self.state.touch()
        await self._configure_nextcloud()
        if self.nextcloud:
            await self.nextcloud.start()
            asyncio.create_task(self._probe_nextcloud(notify=True), name="nc-save-probe")
        self.notify()
        return self.nextcloud_settings()

    async def test_nextcloud(self, url: str, api_key: str, username: str) -> dict:
        if not (api_key or "").strip():
            raise ApiError("Укажите API-ключ Music", 400)
        try:
            normalized = normalize_url(url)
            client = NextcloudClient(
                normalized,
                api_key,
                username,
                cache_dir=os.path.join(self.config.cache_dir, "covers-test"),
                secret=self.state.secret,
                timeout=18.0,
            )
            await client.start()
            try:
                info = await client.ping(timeout=15.0)
                return {"ok": True, **info.to_json()}
            finally:
                await client.close()
        except NextcloudError as exc:
            raise ApiError(exc.message, 400, hint=exc.hint) from exc
        except Exception as exc:
            raise ApiError("Не удалось проверить подключение", 400, hint=redact(exc)) from exc

    def nextcloud_settings(self) -> dict:
        settings = self.state.settings.get("nextcloud", {})
        key = str(settings.get("api_key") or "")
        return {
            "url": str(settings.get("url") or ""),
            "username": str(settings.get("username") or ""),
            "has_key": bool(key),
            "key_hint": "••••" if key else "",
            "configured": bool(settings.get("url") and key),
            "error": self.nextcloud_error
            or (self.nextcloud.last_error if self.nextcloud else None),
        }

    # ------------------------------------------------------------------ smb library
    async def update_smb(
        self,
        url: str,
        username: str,
        password: str,
        domain: str,
        version: str = "",
    ) -> dict:
        try:
            await self.smb.configure(url, username, password, domain, version)
        except SmbError as exc:
            raise ApiError(str(exc), 400) from exc
        self.notify()
        return self.smb.public_settings()

    async def clear_smb(self) -> dict:
        try:
            await self.smb.clear()
        except SmbError as exc:
            raise ApiError(str(exc), 400) from exc
        self.notify()
        return self.smb.public_settings()

    async def reconnect_smb(self) -> dict:
        try:
            await self.smb.reconnect()
        except SmbError as exc:
            raise ApiError(str(exc), 409) from exc
        self.notify()
        return self.smb.public_settings()

    async def check_usb(self) -> bool:
        """Return whether the same USB mount is still present."""
        if not self.config.enabled("usb"):
            return False
        previous = self.usb.volume.identity
        if await self.usb.refresh():
            if previous[1]:
                async with self._control_lock:
                    await self.player.usb_removed()
            self.index_due.pop("usb", None)
            self.notify()
        return bool(previous[1]) and self.usb.volume.identity == previous

    async def usb_browse(self, path: str) -> dict:
        try:
            return await self.usb.browse(path)
        except SmbError as exc:
            raise ApiError(str(exc), 409, code="usb") from exc

    async def usb_tracks(self, offset: int, limit: int) -> dict:
        try:
            tracks = await self.usb.all_tracks(offset, limit)
        except SmbError as exc:
            raise ApiError(str(exc), 409, code="usb") from exc
        return {"items": [t.to_json() for t in tracks], "offset": offset,
                "limit": limit, "has_more": len(tracks) == limit}

    async def update_webdav(self, data: dict, *, clear: bool = False) -> dict:
        async with self._dav_lock:
            config = {} if clear else webdav.settings(data, self.webdav.config)
            candidate = webdav.DavLibrary(config, self.state.secret)
            if not clear:
                await candidate.browse("")
            async with self._control_lock:
                if config == self.webdav.config:
                    self.webdav.status = candidate.status
                else:
                    await self.player.release_source("webdav", "Настройки WebDAV изменились")
                    self.webdav = candidate
                    self.state.settings["webdav"] = config
                    self.index_due.pop("webdav", None)
                    self.state.touch()
                self.notify()
                return self.webdav.public_settings()

    async def smb_browse(self, path: str) -> dict:
        try:
            return await self.smb.browse(path)
        except SmbError as exc:
            raise ApiError(str(exc), 409, code="smb") from exc

    async def smb_tracks(self, offset: int, limit: int) -> dict:
        try:
            tracks = await self.smb.all_tracks(offset, limit)
        except SmbError as exc:
            raise ApiError(str(exc), 409, code="smb") from exc
        return {
            "items": [t.to_json() for t in tracks],
            "offset": offset,
            "limit": limit,
            "has_more": len(tracks) == limit,
        }

    # ------------------------------------------------------------------ audio/devices
    def equalizer_gains(self) -> list[float]:
        raw = self.state.settings.get("equalizer_gains", [])
        gains = []
        for value in raw[: len(EQ_FREQS)]:
            try:
                gains.append(max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, float(value))))
            except (TypeError, ValueError):
                gains.append(0.0)
        return gains + [0.0] * (len(EQ_FREQS) - len(gains))

    def requested_dac_format(self) -> str:
        value = str(self.state.settings.get("dac_format", "auto"))
        return value if value in FORMAT_ALSA.values() else "auto"

    def requested_dac_rate(self) -> int:
        try:
            value = int(self.state.settings.get("dac_rate", 0) or 0)
        except (TypeError, ValueError):
            return 0
        return value if value in RATES else 0

    def _target_rate(self) -> int:
        if not self.state.settings["hifi"].get("match_rate"):
            return self.requested_dac_rate()
        if self.active_source != "nextcloud" or not self.player.current:
            return 0
        rate = self.player._audio_snapshot(self.player.current).get("sample_rate")
        return rate if rate in RATES else 0

    async def set_hifi(self, data: dict) -> dict:
        action = data.get("action", "apply")
        async with self._audio_lock, self._control_lock:
            settings = self.state.settings
            slot = data.get("slot", "A")
            if slot not in ("A", "B"):
                raise ApiError("Выберите профиль A или B")
            profiles = settings["dac_profiles" if slot == "A" else "dac_profiles_b"]
            if action == "levels":
                try:
                    levels = hifi.source_levels(data.get("levels"))
                except ValueError as exc:
                    raise ApiError(str(exc)) from exc
                for name in hifi.SOURCES:
                    if name not in data["levels"]:
                        levels[name] = settings.get("source_levels", {}).get(name, 100)
                settings["source_levels"] = levels
                self.state.touch()
                await self.player.levels_changed()
                if self.active_dac:
                    await self.audio.apply_volume(self.active_dac.node_id)
                self.notify()
                return self.devices_snapshot()
            if action in ("save", "restore"):
                if not self.active_dac or data.get("uid") != self.active_dac.uid:
                    raise ApiError("Выбранный ЦАП изменился", 409)
                uid = self.active_dac.uid
                if action == "save":
                    profiles[uid] = {k: copy.deepcopy(settings[k]) for k in hifi.PROFILE_KEYS}
                else:
                    if uid not in profiles:
                        raise ApiError("Нет профиля для этого ЦАП", 404)
                    if self.inputs.kind:
                        raise ApiError("Сначала остановите сетевой приёмник в разделе «Эфир»", 409)
                    saved = profiles[uid]
                    try:
                        cfg = self._read_profile(saved)
                    except (ValueError, OverflowError) as exc:
                        raise ApiError("Профиль повреждён. Сохраните настройки заново", 409) from exc
                    settings.update({key:copy.deepcopy(saved[key]) for key in hifi.PROFILE_KEYS})
                    settings["hifi"] = copy.deepcopy(cfg)
            elif action == "apply":
                try:
                    incoming = data.get("options")
                    if (isinstance(incoming, dict) and "filter_types" not in incoming
                            and any(t != "PK" for t in settings["hifi"].get("filter_types", []))):
                        raise ApiError("Обновите пульт для редактирования полочных фильтров", 409)
                    settings["hifi"] = hifi.options(incoming)
                except (ValueError, OverflowError) as exc:
                    raise ApiError("Проверьте параметры Hi-Fi") from exc
            else:
                raise ApiError("Неизвестная операция Hi-Fi")
            self.state.touch()
            if action != "save":
                async with self._transition(bool(self._meter_sink())):
                    await self.player.refresh_replaygain()
                    if self.active_dac:
                        await self._configure_output_locked(self.active_dac)
        self.notify()
        return self.devices_snapshot()

    def _output_signature(self, active: Optional[UsbDac]) -> Optional[tuple]:
        if active is None:
            return None
        return (
            active.uid,
            active.node_id,
            self.requested_dac_format(),
            self._target_rate(),
        )

    def _transition(self, enabled: bool):
        return self.audio.fade.switch(enabled, self._meter_sink)

    def _library_transition(self, target: Track | None):
        switching = self.active_source == "bluetooth" or bool(self.inputs.kind)
        if target and self.player.playing:
            switching |= target.source != self.audio.volume_source
        return self._transition(switching)

    async def _configure_output_locked(self, active: Optional[UsbDac]) -> dict:
        """Keep gain down until the format, route and arbitration are stable."""
        async with self._transition(active is not None and bool(self._meter_sink())):
            return await self._rebuild_output_locked(active)

    async def _rebuild_output_locked(self, active: Optional[UsbDac], *, preparing_input: bool = False) -> dict:
        station_to_resume = None
        if self.inputs.kind:
            if (self.inputs.kind == "radio" and self.active_dac and active
                    and self.active_dac.uid == active.uid and not self.inputs.finished and not self._closing):
                station_to_resume = next((s for s in self.state.settings["stations"]
                                          if s["id"] == self.inputs.station_id), None)
            await self.inputs.stop()
            if not station_to_resume:
                self.inputs.error = "Сменился выход. Включите вход повторно."
        rate = self._target_rate()
        was_playing = self.player.playing
        if was_playing:
            await self.player.pause()

        info = await self.audio.configure_output(
            active,
            self.equalizer_gains(),
            self.requested_dac_format(),
            rate,
        )
        if active and not info.get("route_ready") and self.audio.active is None:
            # The USB device vanished while ALSA was reopening for the new format.
            active = None
            info = await self.audio.configure_output(None, self.equalizer_gains(), "auto", 0)
        if was_playing and (active is None or not info.get("route_ready")):
            current = self.player.current
            self.arbiter.create_interruption(
                reason="dac", track_id=current.id if current else None,
                position=self.player.position, index=self.player.index,
            )
            was_playing = False
        self.active_dac = active
        self._silent_ready = active is None and bool(info.get("route_ready"))
        self.route_error = None if info.get("route_ready") else "Не удалось переключить выход PipeWire"
        self._output_sig = self._output_signature(active)
        if was_playing and active is not None:
            await self.player.play()
        if station_to_resume:
            self.inputs.error = "Радио остановлено. Проверьте маршрут и повторите запуск."
            if active and info.get("route_ready") and not was_playing:
                await self._sync_bluetooth_mute(True, force=True)
                if not self._bt_mute_retry_at:
                    try:
                        await self.audio.use_source("radio")
                        await self.inputs.start("radio", EQ_SINK if self.audio.eq_active else active.node_name,
                                                station_to_resume)
                        self.active_source = "radio"
                    except (OSError,ValueError) as exc:
                        log.warning("Radio restart failed: %s", type(exc).__name__)
        # During input startup the queue is paused and Bluetooth must stay muted.
        if not preparing_input:
            await self._source_tick_locked(force=True)
        return info

    async def on_audio_refresh(self) -> None:
        async with self._audio_lock:
            devices = await self.audio.list_dacs()
            if self.audio.fade.retry_due:
                async with self._control_lock:
                    await self.audio.fade.restore()
            selection: Selection = select_dac(
                devices,
                mode=str(self.state.output.get("mode", "auto")),
                preferred_uid=self.state.output.get("preferred_uid"),
                last_uid=self.state.output.get("last_uid"),
                previous_uids=self._previous_uids,
                initial=not self._audio_initialized,
                current_uid=self.active_dac.uid if self.active_dac else None,
            )
            self._audio_initialized = True
            new_uids = {d.uid for d in devices}
            device_set_changed = new_uids != self._previous_uids
            self._previous_uids = new_uids
            self.preferred_missing = selection.preferred_missing
            previous = self.active_dac
            active = selection.active
            needs_rebuild = active is None and (previous is not None or not self.audio.route_ready)
            if active is not None:
                needs_rebuild = (
                    self._output_sig != self._output_signature(active)
                    or not self.audio.route_ready
                    or previous is None
                )
            if needs_rebuild:
                async with self._control_lock:
                    info = await self._configure_output_locked(active)
                    active = self.active_dac
                if active is not None:
                    self.state.output["last_uid"] = active.uid
                    self.state.output["last_node_name"] = active.node_name
                    self.state.touch()
                if info.get("equalizer_error"):
                    log.warning("Equalizer: %s", info["equalizer_error"])
                if info.get("format_error"):
                    log.warning("DAC format: %s", info["format_error"])
                log.info(
                    "Active DAC: %s",
                    f"{active.description} ({active.uid})" if active else "none",
                )
                self.notify()
            elif active is not None:
                self.active_dac = self.audio.active = active
                if active.actual_rate:
                    self.audio.actual_rate = active.actual_rate
                if active.actual_format:
                    self.audio.actual_format = active.actual_format
                if (device_set_changed or previous is None or previous.state != active.state
                        or previous.live_mode != active.live_mode):
                    self.notify()

    async def set_output_mode(self, mode: str, uid: Optional[str] = None) -> dict:
        if mode not in ("auto", "pinned"):
            raise ApiError("Неизвестный режим выхода")
        self.state.output["mode"] = mode
        if mode == "pinned":
            if not uid:
                raise ApiError("Выберите USB-ЦАП")
            self.state.output["preferred_uid"] = uid
        else:
            self.state.output["preferred_uid"] = None
        self.state.touch()
        await self.on_audio_refresh()
        self.notify()
        return self.devices_snapshot()

    async def set_volume(self, volume: Optional[int] = None, muted: Optional[bool] = None) -> None:
        if volume is not None:
            try:
                volume = int(volume)
            except (TypeError, ValueError):
                raise ApiError("Громкость должна быть числом")
            self.state.settings["volume"] = max(0, min(self.state.settings["max_volume"], volume))
        if muted is not None:
            self.state.settings["muted"] = bool(muted)
        self.state.touch()
        await self.audio.apply_volume(
            self.active_dac.node_id if self.active_dac else await self.audio.ensure_silent_sink()
        )
        self.notify()

    def equalizer_snapshot(self) -> dict:
        return {
            "gains": self.equalizer_gains(),
            "bands": list(EQ_FREQS),
            "active": bool(self.audio.eq_active),
            "error": self.audio.equalizer_error,
            "min": EQ_GAIN_MIN,
            "max": EQ_GAIN_MAX,
        }

    def format_snapshot(self) -> dict:
        fmt, rate, source = self.active_dac.live_mode if self.active_dac else ("", 0, "")
        return {
            "requested_format": self.requested_dac_format(),
            "requested_rate": self.requested_dac_rate(),
            "actual_format": fmt,
            "actual_rate": rate,
            "actual_source": source,
            "actual_label": live_mode_label(self.active_dac),
            "error": self.audio.format_error,
        }

    async def set_dac_format(self, alsa_format: str, rate: int) -> dict:
        if alsa_format not in ("auto", *FORMAT_ALSA.values()):
            raise ApiError("Неизвестный формат ЦАПа")
        try:
            rate = int(rate)
        except (TypeError, ValueError):
            raise ApiError("Частота должна быть числом")
        if rate != 0 and rate not in RATES:
            raise ApiError("Неподдерживаемая частота")
        self.state.settings["dac_format"] = alsa_format
        self.state.settings["dac_rate"] = rate
        self.state.touch()
        if self.active_dac is not None:
            async with self._control_lock:
                await self._configure_output_locked(self.active_dac)
        self.notify()
        return self.devices_snapshot()

    async def set_equalizer(self, gains: list[float]) -> dict:
        if not isinstance(gains, list) or len(gains) != len(EQ_FREQS):
            raise ApiError(f"Нужно {len(EQ_FREQS)} значений эквалайзера")
        cleaned: list[float] = []
        for value in gains:
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ApiError("Значения эквалайзера должны быть числами") from None
            cleaned.append(max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, number)))
        self.state.settings["equalizer_gains"] = cleaned
        self.state.touch()
        ok = await self.audio.set_equalizer(cleaned)
        if not ok and self.active_dac is not None:
            # Runtime Props are not implemented by every PipeWire build.
            # Rebuilding the LADSPA sink is the safe fallback.
            async with self._control_lock:
                await self._configure_output_locked(self.active_dac)
        self.notify()
        return self.equalizer_snapshot()

    async def channel_test(self, channel: str) -> dict:
        if self.active_dac is None:
            raise ApiError("USB-ЦАП не подключён", 409)
        if self.state.settings.get("muted"):
            raise ApiError("Звук выключен (mute)", 409)
        async with self._control_lock:
            if self.inputs.kind:
                raise ApiError("Сначала отключите сетевой вход", 409)
            self._testing = True
            was_playing = self.player.playing
            previous_mute = self._bt_muted
            try:
                if was_playing:
                    await self.player.pause()
                await self._sync_bluetooth_mute(True, force=True)
                ok, message = await self.audio.play_channel_test(channel)
                if not ok:
                    raise ApiError(message, 500)
                return {"ok": True, "channel": channel}
            finally:
                if previous_mute is not None:
                    await self._sync_bluetooth_mute(previous_mute, force=True)
                if was_playing and self.active_source == "nextcloud":
                    await self.player.play()
                self._testing = False
                self.notify()

    @staticmethod
    def _read_profile(saved: dict) -> dict:
        if not isinstance(saved, dict) or not all(k in saved for k in hifi.PROFILE_KEYS):
            raise ValueError("Неполный профиль")
        gains = saved["equalizer_gains"]
        if (saved["dac_format"] not in ("auto", *FORMAT_ALSA.values())
                or type(saved["dac_rate"]) is not int or saved["dac_rate"] not in (0, *RATES)
                or saved["replaygain"] not in ("off", "track", "album")
                or not isinstance(gains, list) or len(gains) != len(EQ_FREQS)
                or any(type(g) not in (int, float) or not EQ_GAIN_MIN <= g <= EQ_GAIN_MAX for g in gains)):
            raise ValueError("Некорректный профиль")
        return hifi.options(saved["hifi"])

    def _profile_slots(self) -> dict:
        settings = self.state.settings
        slots = {}
        for name, key in (("A", "dac_profiles"), ("B", "dac_profiles_b")):
            saved = settings[key].get(self.active_dac.uid) if self.active_dac else None
            if not saved:
                slots[name] = None
                continue
            try:
                cfg = self._read_profile(saved)
            except (ValueError, OverflowError):
                slots[name] = None
                continue
            matches = cfg == hifi.options(settings["hifi"]) and all(
                saved.get(k) == settings[k] for k in hifi.PROFILE_KEYS if k != "hifi")
            slots[name] = {"mode":cfg["mode"], "balance":cfg["balance"], "matches":matches}
        return slots

    def devices_snapshot(self) -> dict:
        return {
            "devices": [d.to_json() for d in self.audio.devices],
            "active": self.active_dac.to_json() if self.active_dac else None,
            "mode": self.state.output.get("mode", "auto"),
            "preferred_uid": self.state.output.get("preferred_uid"),
            "preferred_missing": self.preferred_missing,
            "route_error": self.route_error,
            "hifi": hifi.options(self.state.settings["hifi"]),
            "signal_check": True,
            "profile": bool(self.active_dac and self.active_dac.uid in self.state.settings["dac_profiles"]),
            "profiles": self._profile_slots(),
            "source_levels": hifi.source_levels(self.state.settings.get("source_levels", {})),
            "target_rate": self._target_rate(),
            "format": self.format_snapshot(),
            "equalizer": self.equalizer_snapshot(),
        }

    # ------------------------------------------------------------------ source arbitration
    def music_snapshot(self) -> dict:
        settings = self.state.settings
        return {**self.inputs.snapshot(settings["stations"]), "directory": self.config.enabled("radio"), "alarm": settings["alarm"],
                **({"podcasts": self.podcasts.revision} if self.config.enabled("podcast") else {}),
                "timezone": datetime.now().astimezone().tzname(), "scrobble": settings["scrobble"],
                "scrobble_status": self.scrobble_status, "alarm_status": self.alarm_status}

    async def music_command(self, data: dict) -> dict:
        settings = self.state.settings
        stations = settings["stations"]
        action = data.get("action")
        item = next((s for s in stations if s["id"] == data.get("id")), None)
        if action not in ("stop","settings") and not self.config.enabled("radio") and (
                action in ("find_station","save_station","add","remove") or data.get("kind") == "radio"):
            raise ApiError("Интернет-радио отключено", 409)
        if action in ("find_station","save_station"):
            try:
                if action == "find_station":
                    return await self.radio_directory.search(data,stations)
                data = self.radio_directory.pick(data.get("id"))
                action = "add"
            except ValueError as exc:
                raise ApiError(str(exc)) from exc
        if action == "add":
            if len(stations) >= 80:
                raise ApiError("Сохранено 80 станций")
            try:
                entry = station(data.get("name"), data.get("url"))
            except (TypeError, ValueError, UnicodeError) as exc:
                raise ApiError("Введите название и прямой публичный HTTP(S) адрес станции") from exc
            if any(s["url"] == entry["url"] for s in stations):
                raise ApiError("Станция уже сохранена", 409)
            stations.append(entry)
        elif action == "remove":
            if not item or self.inputs.station_id == item["id"]:
                raise ApiError("Остановите эфир и выберите сохранённую станцию", 409)
            stations.remove(item)
        elif action == "settings":
            if type(data.get("scrobble")) is not bool:
                raise ApiError("Проверьте настройку скробблинга")
            try:
                settings["alarm"] = alarm_time(data.get("alarm"))
            except ValueError as exc:
                raise ApiError(str(exc)) from exc
            settings["scrobble"] = data["scrobble"]
            self.alarm_status = self.scrobble_status = ""
            if not settings["scrobble"]:
                self.listening = Listening()
        elif action in ("start", "stop"):
            # Never apply a graph captured before the source changed.
            async with self._audio_lock, self._control_lock:
                if action == "stop":
                    async with self._transition(bool(self.inputs.kind)):
                        await self.inputs.stop()
                        self.inputs.error = ""
                        await self._source_tick_locked(force=True)
                else:
                    await self._start_input(data.get("kind"), item)
        else:
            raise ApiError("Неизвестная команда музыкального центра")
        self.state.touch()
        self.notify()
        return self.music_snapshot()

    async def _start_input(self, kind: str, item: dict | None) -> None:
        if not isinstance(kind, str) or not self.inputs.available.get(kind):
            raise ApiError("Установите компонент приёмника и перезапустите Vega", 409)
        if kind == "radio" and not item:
            raise ApiError("Выберите радиостанцию")
        if not self.active_dac or not self.audio.route_ready or self._testing:
            raise ApiError("Проверьте USB-ЦАП", 409)
        unit = {"airplay": "shairport-sync", "dlna": "gmediarender", "spotify": "librespot"}.get(kind)
        if unit and sys.platform == "linux":
            code, _, _ = await self.audio.runner.run(
                ["systemctl", "is-active", "--quiet", unit + ".service"], timeout=4)
            if code == 0:
                raise ApiError(f"Уже работает системная служба {unit}. Проверьте vega-status", 409)
        async with self._transition(True):
            self._cancel_bt_retry()
            self.arbiter.clear_interruption()
            await self.player.pause()
            if self.player.mpv and self.player.mpv.is_alive() and self.player.loaded:
                try:
                    if await self.player.mpv.get_property("pause") is not True:
                        raise ApiError("Не удалось поставить очередь на паузу", 409)
                except Exception as exc:
                    raise ApiError("Не удалось подтвердить паузу", 409) from exc
            await self._sync_bluetooth_mute(True, force=True)
            if self._bt_mute_retry_at:
                raise ApiError("Не удалось приглушить Bluetooth", 409)
            await self.inputs.stop()
            self.active_source = kind
            if self.state.settings["hifi"].get("match_rate") and self._output_sig and self._output_sig[-1]:
                # Already inside the fade and both locks. Do not re-arbitrate before startup.
                await self._rebuild_output_locked(self.active_dac, preparing_input=True)
                await self._sync_bluetooth_mute(True, force=True)
                if not self.active_dac or not self.audio.route_ready or self._bt_mute_retry_at:
                    raise ApiError("Проверьте маршрут звука", 409)
            sink = EQ_SINK if self.audio.eq_active else self.active_dac.node_name
            try:
                await self.audio.use_source(kind)
                await self.inputs.start(kind, sink, item)
            except (OSError, ValueError) as exc:
                await self._source_tick_locked(force=True)
                raise ApiError("Не удалось запустить приёмник", 503) from exc
            self.active_source = kind
            self._bt_fault = False

    async def _check_alarm(self, now: datetime) -> None:
        settings = self.state.settings
        if not settings["alarm"] or not claim_alarm(settings, now):
            return
        self.state.touch()
        if (self._closing or not self.active_dac or not self.audio.route_ready
                or self.inputs.kind or self._testing or self.sleep_until
                or self.player.playing or self.player.retry_at or not self.player.current
                or self.arbiter.mode == "bluetooth" or self._bluetooth_streaming()
                or settings["muted"] or not settings["volume"]):
            self.alarm_status = "Пропущен · проверьте очередь, источник и громкость"
        else:
            await self._prepare_user_playback()
            self.alarm_status = "Запущен" if await self.player.play() else "Ошибка запуска"
        self.notify()

    def _listen(self) -> None:
        if not self.state.settings["scrobble"] or not self.nextcloud:
            return
        p = self.player
        if self.listening.observe(p.current, p.playing and self.active_source == "nextcloud",
                                  p.position, p.duration):
            task = asyncio.create_task(self._submit_listen(self.nextcloud, p.current.id))
            self._submissions.add(task)
            task.add_done_callback(self._submissions.discard)

    async def _submit_listen(self, client: NextcloudClient, track_id: str) -> None:
        if client is not self.nextcloud or not self.state.settings["scrobble"]:
            return
        try:
            await client.scrobble(track_id)
            self.scrobble_status = "Прослушивание отправлено"
        except NextcloudError:
            self.scrobble_status = "Сервер не принял прослушивание"
        self.notify()

    def _meter_sink(self) -> str | None:
        if not self.active_dac or self.state.settings.get("muted"):
            return None
        if self.inputs.kind or self.player.playing or (self.active_source == "bluetooth" and self._bt_streaming):
            return self.active_dac.node_name
        return None

    def set_sleep_timer(self, minutes: int) -> None:
        if type(minutes) is not int or not 0 <= minutes <= 720:
            raise ApiError("Таймер принимает от 0 до 720 минут")
        self.sleep_until = time.time() + minutes * 60 if minutes else 0.0
        self.notify()

    async def _sleep_if_due(self) -> None:
        if not self.sleep_until or time.time() < self.sleep_until:
            return
        self.sleep_until = 0.0
        self.player.cancel_retry()
        if self.inputs.kind:
            await self.inputs.stop()
            await self.set_volume(muted=True)
        self.arbiter.clear_interruption()
        if self.active_source == "bluetooth":
            await self.set_volume(muted=True)
            if self.bluetooth.avrcp_available:
                await self.bluetooth.avrcp("pause")
        if self.player.playing or self.player.wanted_playing:
            await self.player.pause()
        self.notify()

    async def _audio_health_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                self.service_states = await self.audio.recover_services()
                if "failed" in self.service_states.values():
                    self.audio.route_ready = False
                    self.notify()
            except Exception as exc:
                log.warning("Audio health: %s", redact(exc))

    async def repair_output(self, revision: int | None = None) -> dict:
        async with self._audio_lock, self._control_lock:
            if revision is not None and (
                    revision != self._bt_user_revision or not self._bt_recovery_current()):
                return self.devices_snapshot()
            if self._testing or not self.active_dac:
                raise ApiError("Выход недоступен", 409)
            if revision is None:
                self._cancel_bt_retry()
            self._bt_muted = None
            info = await self._configure_output_locked(self.active_dac)
            self.notify()
            if not info.get("route_ready"):
                raise ApiError("Не удалось восстановить маршрут", 503)
            return self.devices_snapshot()

    async def _repair_bt_output(self, revision: int) -> None:
        try:
            await self.repair_output(revision)
        except Exception as exc:
            log.warning("BT output repair: %s", redact(exc))

    async def _source_loop(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            if self._testing:
                continue
            try:
                if self.state.settings["alarm"]:
                    async with self._control_lock:
                        await self._check_alarm(datetime.now())
                await self._source_tick()
                if time.monotonic() >= self._usb_check:
                    self._usb_check = time.monotonic() + (3 if self.usb.configured else 15)
                    await self.check_usb()
                await self._maintain_player()
                self._listen()
                if time.monotonic() >= self._next_index_check:
                    self._next_index_check = time.monotonic() + 15
                    self._scheduled_index(time.monotonic())
                if (self.active_dac and self._output_sig and self.state.settings["hifi"].get("match_rate")
                        and self._output_sig[-1] != self._target_rate()):
                    async with self._audio_lock, self._control_lock:
                        if self.active_dac and self._output_sig and self._output_sig[-1] != self._target_rate():
                            await self._configure_output_locked(self.active_dac)
                            self.notify()
            except Exception as exc:
                log.warning("source loop: %s", redact(exc))

    def _station_tick(self) -> None:
        station, player = self.yandex.station, self.player
        if not station:
            return
        if player.revision != station.revision or player.shuffle or station.scope != self.yandex.scope:
            self.yandex.station = None
            self.notify()
            return
        if not player.playing or not player.current or self._closing:
            return
        if station.last is player.current:
            station.position = player.position
        if self._station_task and not self._station_task.done():
            return
        refill = len(player.queue)-player.index <= 3 and time.monotonic() >= station.retry
        if refill or (station.seed and station.last is not player.current):
            self._station_task = asyncio.create_task(self._station_step(station, refill))

    async def _station_step(self, station: Station, refill: bool) -> None:
        player = self.player
        def valid():
            return (not self._closing and self.yandex.station is station and not player.shuffle
                    and player.revision == station.revision)
        try:
            if not valid() or not player.playing:
                return
            song = player.current
            if station.seed and song and station.last is not song:
                previous, seconds = station.last, station.position
                station.last, station.position = song, player.position
                await self.yandex.feedback(station, previous, seconds, song)
            if not refill or not valid() or not player.playing:
                return
            tracks = await self.yandex.refill(station, player.queue)
            async with self._control_lock:
                if not valid():
                    return
                if station.seed:
                    player.extend_station(tracks)
                else:
                    await player.add(tracks)
                    if not station.continuation:
                        self.yandex.station = None
                station.revision = player.revision
                self.notify()
        except Exception as exc:
            station.retry = time.monotonic()+15
            log.warning("Yandex queue update failed (%s)", type(exc).__name__)
            self.notify()

    async def _maintain_player(self) -> None:
        self._station_tick()
        player = self.player
        if player.playing and player.current and player.current is not self._last_song:
            song = player.current
            self._last_song = song
            if (song.source in ("smb", "nextcloud", "podcast") or
                    (song.source == "usb" and self.usb.configured and song.id.startswith(self.usb.volume.prefix))):
                await asyncio.to_thread(self.collection.save, self.scope(song.source), [song.to_json()], "played")
            elif song.source == "yandex" and self.yandex.scope:
                self.yandex.resolve(song.id)
                await asyncio.to_thread(self.collection.save,self.yandex.scope,[song.to_json()],"played")
            elif song.source == "webdav" and self.webdav.configured:
                try:
                    self.webdav.resolve(song.id)
                except webdav.DavError:
                    log.info("WebDAV library changed before history update")
                else:
                    await asyncio.to_thread(self.collection.save, self.scope("webdav"), [song.to_json()], "played")
        if player.retry_at:
            async with self._control_lock:
                if (self._closing or not self.active_dac or self.active_source != "nextcloud"
                        or self._testing or self._bluetooth_streaming()):
                    player.cancel_retry()
                else:
                    await player.retry_stream()
            return
        if player.mpv and player.mpv.is_alive():
            return
        if time.monotonic() < self._mpv_retry or self._closing:
            return
        async with self._control_lock:
            if player.mpv and player.mpv.is_alive():
                return
            self._mpv_retry = time.monotonic() + 30
            resume = (player.wanted_playing and self.active_source == "nextcloud"
                      and self.active_dac is not None and not self._bluetooth_streaming())
            player.loaded = False
            player.playing = player.wanted_playing = False
            if await player.ensure_mpv() and resume:
                await player.play()
            self.notify()

    def _bluetooth_streaming(self, snap: Optional[dict] = None) -> bool:
        if not self.config.enabled("bluetooth"):
            return False
        snap = snap or self.bluetooth.snapshot()
        if not snap.get("connected"):
            return False
        # AVRCP describes a player. It can say "paused" while another
        # application on the same host is sending audio over A2DP.
        if snap.get("transport_active"):
            return True
        avrcp_status = str(((snap.get("avrcp") or {}).get("status")) or "")
        if avrcp_status:
            return avrcp_status == "playing"
        return bool(snap.get("streaming")) or self.audio.bluetooth_running

    async def _sync_bluetooth_mute(self, muted: bool, *, force: bool = False) -> None:
        """Apply the arbiter's choice once per stream, including late arrivals."""
        if not self.config.enabled("bluetooth"):
            return
        now = time.monotonic()
        retry = bool(self._bt_mute_retry_at) and now >= self._bt_mute_retry_at
        if force or muted != self._bt_muted or retry:
            await self.audio.list_bluez_nodes()
        # PipeWire can reuse an ID on reconnect. A state change alone (e.g.
        # RUNNING -> IDLE) must not cause wpctl -> pw-mon -> wpctl loops.
        targets = {i: serial for i, (serial, _) in self.audio.bluetooth_nodes.items()}
        if not (force or muted != self._bt_muted or retry or targets != self._bt_mute_targets):
            return
        ok = await self.audio.set_bluetooth_muted(muted, list(targets))
        self._bt_muted = muted
        self._bt_mute_targets = targets
        self._bt_mute_retry_at = 0.0 if ok else time.monotonic() + 5.0

    async def _source_tick(self, force: bool = False) -> None:
        async with self._control_lock:
            await self._source_tick_locked(force=force)

    async def _source_tick_locked(self, force: bool = False) -> None:
        mode = str(self.state.settings.get("source_mode", "auto"))
        suspended = mode == "bluetooth" and not self.config.enabled("bluetooth")
        if suspended:
            mode = "auto"
        if self.arbiter.mode != mode:
            self.arbiter.set_mode(mode)
        await self._sleep_if_due()
        if self.inputs.finished:
            self.inputs.error = self.inputs.error or "Приёмник завершил работу. Проверьте пакеты и занятые порты."
            await self.inputs.stop()
            self.notify()
        if self.inputs.kind and (not self.active_dac or not self.audio.route_ready):
            await self.inputs.stop()
        if self.inputs.kind and self.active_dac:
            self._bt_streaming = self._bluetooth_streaming()
            await self._sync_bluetooth_mute(True, force=force)
            if not self._bt_mute_retry_at:
                return
            await self.inputs.stop()
            self.inputs.error = "Не удалось приглушить Bluetooth"
        snap = self.bluetooth.snapshot()
        bt_connected = bool(snap.get("connected"))
        bt_streaming = self._bluetooth_streaming(snap)
        self._bt_streaming = bt_streaming
        current = self.player.current
        data = ArbitrationInput(
            mode=self.arbiter.mode,
            dac_present=self.active_dac is not None and self.audio.route_ready,
            bt_connected=bt_connected,
            bt_streaming=bt_streaming,
            nc_playing=self.player.playing,
            nc_has_queue=bool(self.player.queue),
            auto_resume=bool(self.state.settings.get("auto_resume_nextcloud", True)),
            now=time.time(),
            nc_track_id=current.id if current else None,
            nc_position=self.player.position,
            nc_index=self.player.index,
        )
        actions = self.arbiter.tick(data)
        changed = force
        if actions.active != "nextcloud" and self.player.retry_at:
            self.player.cancel_retry()
        switch = (actions.active != self.active_source and actions.active != "none"
                  and (self.player.playing or bt_streaming or actions.stopped_bluetooth))
        async with self._transition(switch or actions.resume_nc):
            if actions.pause_nc and self.player.playing:
                await self.player.pause()
                changed = True
            if actions.active == "bluetooth":
                await self.audio.use_source("bluetooth")
            await self._sync_bluetooth_mute(actions.mute_bt, force=actions.started_bluetooth)
            if actions.active == "nextcloud" and current:
                await self.audio.use_source(current.source)
            if actions.active != self.active_source:
                self.active_source = actions.active
                changed = True
            if actions.resume_nc and not self._bt_mute_retry_at:
                ok = await self.player.play()
                if ok:
                    self.arbiter.clear_interruption()
                changed = True
        self._check_bluetooth(snap, actions.active)
        route_sig = (
            bt_connected, bool(snap.get("transport_active")),
            (snap.get("avrcp") or {}).get("status") or "-",
            tuple(sorted(self.audio.bluetooth_nodes.items())), self.audio.bluetooth_codec,
            actions.active, actions.mute_bt, bool(self._bt_mute_retry_at),
            self.active_dac.state if self.active_dac else "absent",
            bool(self.state.settings.get("muted")),
        )
        if route_sig != self._bt_route_sig:
            if bt_connected or (self._bt_route_sig and self._bt_route_sig[0]):
                log.info(
                    "BT route connected=%s transport=%s avrcp=%s nodes=%s codec=%s "
                    "source=%s mute_requested=%s retry=%s dac=%s master_mute=%s", *route_sig
                )
            self._bt_route_sig = route_sig
        bt_sig = (
            bt_connected,
            bt_streaming,
            snap.get("transport_active"), self._bt_fault, self.watchdog.last_state,
            self.audio.bluetooth_codec if bt_connected else None,
            round(float(snap.get("pairing_until") or 0), 1),
            tuple((d.get("address"), d.get("connected"), d.get("paired")) for d in snap.get("devices", [])),
            # Compare BlueZ samples, not the interpolated playback clock.
            self.bluetooth.media_path, self.bluetooth.player,
            self.bt_art.cover_id, self.bt_art.status,
        )
        if bt_sig != self._bt_sig:
            self._bt_sig = bt_sig
            changed = True
        if not suspended and self.arbiter.mode != self.state.settings.get("source_mode", "auto"):
            self.state.settings["source_mode"] = self.arbiter.mode
            self.state.touch()
            changed = True
        if changed:
            self.notify()

    def _require_bluetooth(self) -> None:
        if not self.config.enabled("bluetooth"):
            raise ApiError("Bluetooth отключён. Проверьте раздел «Модули»", 409)

    async def set_source_mode(self, mode: str) -> dict:
        if mode == "bluetooth":
            self._require_bluetooth()
        if mode not in ("auto", "nextcloud", "bluetooth"):
            raise ApiError("Неизвестный режим источника")
        async with self._control_lock, self._transition(bool(self.inputs.kind)):
            await self.inputs.stop()
            self.inputs.error = ""
            self._cancel_bt_retry()
            self.arbiter.set_mode(mode)
            self.state.settings["source_mode"] = mode
            self.state.touch()
            await self._source_tick_locked(force=True)
        self.notify()
        return self.snapshot()

    async def _prepare_user_playback(self) -> None:
        if self.active_dac is None:
            raise ApiError("Подключите USB-ЦАП", 409, code="no_dac")
        await self.inputs.stop()
        self.inputs.error = ""
        self._cancel_bt_retry()
        if self.arbiter.mode == "bluetooth":
            self.arbiter.set_mode("nextcloud")
            self.state.settings["source_mode"] = "nextcloud"
        self.arbiter.user_play_nextcloud()
        if self._bluetooth_streaming() or self._bt_mute_retry_at:
            await self._sync_bluetooth_mute(True, force=True)
            if self._bt_mute_retry_at:
                raise ApiError("Не удалось приглушить Bluetooth", 409)
        self.active_source = "nextcloud"
        self.state.touch()

    async def player_play(self) -> dict:
        async with self._control_lock, self._library_transition(self.player.current):
            if not self.player.queue:
                raise ApiError("Очередь пуста", 409, code="empty_queue")
            await self._prepare_user_playback()
            ok = await self.player.play()
            if not ok:
                raise ApiError(self.player.last_error or "Не удалось начать воспроизведение", 500)
            await self._source_tick_locked(force=True)
        self.notify()
        return self.player.snapshot()

    async def player_pause(self) -> dict:
        async with self._control_lock:
            self.arbiter.user_pause_nextcloud()
            await self.player.pause()
            await self._source_tick_locked(force=True)
        self.notify()
        return self.player.snapshot()

    async def player_toggle(self) -> dict:
        if self.player.playing:
            return await self.player_pause()
        return await self.player_play()

    async def player_next(self) -> dict:
        async with self._control_lock:
            self.arbiter.take_control()
            await self.player.next(autoplay=self.player.playing)
            await self._source_tick_locked(force=True)
        self.notify()
        return self.player.snapshot()

    async def player_previous(self) -> dict:
        async with self._control_lock:
            self.arbiter.take_control()
            await self.player.previous(autoplay=self.player.playing)
            await self._source_tick_locked(force=True)
        self.notify()
        return self.player.snapshot()

    def _lyrics_track(self) -> Track:
        track = self.player.current
        if self.inputs.kind or self.active_source != "nextcloud" or not track:
            raise ApiError("Выберите трек из библиотеки", 409)
        return track

    async def player_lyrics(self) -> dict:
        track = self._lyrics_track()
        library = {"smb": self.smb, "usb": self.usb, "webdav": self.webdav, "nextcloud": self.nextcloud}.get(track.source)
        if not library:
            raise ApiError("Библиотека недоступна", 409)
        try:
            rows = await library.lyrics(track.id)
        except NextcloudError as exc:
            raise ApiError("Сервер не предоставил текст OpenSubsonic", 502) from exc
        except (SmbError, OSError, webdav.DavError) as exc:
            raise ApiError("Не удалось прочитать LRC из библиотеки", 409) from exc
        if self._lyrics_track() is not track:
            raise ApiError("Трек сменился", 409)
        return {"source": track.source, "id": track.id, "lines": rows}

    async def player_seek(self, position: float, *, expected: dict | None = None) -> dict:
        async with self._control_lock:
            if expected is not None:
                track = self._lyrics_track()
                if expected != {"source": track.source, "id": track.id}:
                    raise ApiError("Трек сменился", 409)
            if self.active_source == "bluetooth":
                raise ApiError("Перематывайте Bluetooth-трек на устройстве-источнике", 409)
            self.arbiter.take_control()
            await self.player.seek(position)
        self.notify()
        return self.player.snapshot()

    def yandex_snapshot(self) -> dict:
        return {**self.yandex.snapshot(self.player.revision), "connect": self.ynison.snapshot()}

    def playback_guard(self) -> tuple:
        p = self.player
        return (p.revision, p.index, p.playing, self.active_source, self.arbiter.mode,
                self.inputs.kind, self.active_dac.uid if self.active_dac else None, self.audio.route_ready)

    async def start_yandex(self, data: dict) -> dict:
        guard = self.playback_guard()
        index = 0
        if data.get("action") == "wave":
            station, tracks = await self.yandex.start_station(data)
        else:
            kind = data.get("list")
            if kind not in ("album", "artist", "likes", "playlist", "chart"):
                raise MusicError("Выберите список треков")
            query = {"action":kind, "page":data.get("page",0), "id":data.get("id")}
            result = await self.yandex.browse(query)
            tracks = [Track.from_json(x) for x in result["items"]]
            index = data.get("index",0)
            if (type(index) is not int or not 0 <= index < len(tracks)
                    or tracks[index].id != data.get("song")):
                raise MusicError("Список изменился. Откройте его заново.")
            station = Station(self.yandex.scope, "", "")
            if result["more"]:
                station.continuation = {**query, "page":query["page"]+1}
        return await self.play_tracks(tracks, index, station=station, guard=guard)

    async def play_tracks(self, tracks: list[Track], index: int = 0, *,
                          station: Station | None = None, guard: tuple | None = None,
                          start: float = 0) -> dict:
        if not tracks:
            raise ApiError("Пустой список треков")
        for track in tracks:
            if track.source == "yandex":
                self.yandex.resolve(track.id)
            if track.source == "webdav":
                self.webdav.resolve(track.id)
        async with self._control_lock, self._library_transition(tracks[max(0, min(index, len(tracks) - 1))]):
            if station:
                if station.scope != self.yandex.scope or guard != self.playback_guard():
                    raise MusicError("Источник или очередь изменились. Повторите запуск.")
            await self._prepare_user_playback()
            self.yandex.station = None
            if station:
                if self.player.shuffle:
                    await self.player.set_shuffle(False)
                if self.player.repeat != "off":
                    await self.player.set_repeat("off")
            ok = await self.player.play_tracks(tracks, index, autoplay=True, start=start)
            if ok and station and (station.seed or station.continuation):
                station.revision = self.player.revision
                self.yandex.station = station
            if not ok:
                raise ApiError(self.player.last_error or "Не удалось начать воспроизведение", 500)
            await self._source_tick_locked(force=True)
        self.notify()
        return self.player.snapshot()

    async def queue_add(self, tracks: list[Track], mode: str = "append") -> dict:
        if not tracks:
            return self.player.snapshot()
        async with self._control_lock:
            for track in tracks:
                if track.source == "yandex":
                    self.yandex.resolve(track.id)
                if track.source == "webdav":
                    self.webdav.resolve(track.id)
            if mode == "next" and len(tracks) == 1:
                await self.player.play_next(tracks[0])
            elif mode == "next":
                for track in reversed(tracks):
                    await self.player.play_next(track)
            else:
                await self.player.add(tracks)
        self.notify()
        return self.player.snapshot()

    async def resume_nextcloud(self) -> dict:
        async with self._control_lock, self._library_transition(self.player.current):
            await self._prepare_user_playback()
            self.arbiter.clear_interruption()
            ok = await self.player.play()
            if not ok:
                raise ApiError("Не удалось продолжить воспроизведение", 500)
            await self._source_tick_locked(force=True)
        self.notify()
        return self.player.snapshot()

    # ------------------------------------------------------------------ bluetooth
    def _bt_watch_route(self, snap: dict, active: str) -> tuple | None:
        # A2DP can remain active while the sender is paused. Use the same
        # eligibility for missing nodes, suspended outputs and frozen PCM.
        dac = self.active_dac
        if (active != "bluetooth" or not dac or not self.audio.route_ready
                or not snap["transport_active"] or self._testing or self._bt_manual or self._closing
                or self.state.settings.get("muted") or self.audio.volume_percent() <= 0
                or (snap.get("avrcp") or {}).get("status") in ("paused", "stopped")):
            return None
        senders = tuple(sorted(d.get("address") or "" for d in snap["devices"] if d.get("connected")))
        if not senders:
            return None
        # UID identifies the device. A recreated graph node also needs its own grace period.
        return dac.uid, dac.node_id, senders

    def _bt_recovery_current(self, address: str | None = None) -> bool:
        snap = self.bluetooth.snapshot()
        devices = [d for d in snap["devices"] if d.get("connected")]
        return bool(self._bt_fault and self._bt_observed_route and self.state.settings.get("bt_recovery")
                    and self._bt_observed_route == self._bt_watch_route(snap, self.active_source)
                    and len(devices) == 1 and devices[0].get("paired") and devices[0].get("trusted")
                    and (address is None or devices[0].get("address") == address)
                    and self.audio.graph_time > 0 and time.monotonic() - self.audio.graph_time <= 20)

    def _check_bluetooth(self, snap: dict, active: str) -> None:
        if not self.config.enabled("bluetooth"):
            return
        now = time.monotonic()
        connected = [d for d in snap["devices"] if d.get("connected")]
        route = self._bt_watch_route(snap, active)
        if self._bt_observed_route is not None and route != self._bt_observed_route:
            self.watchdog.missing_since = self.output_watchdog.missing_since = None
            self.link_watchdog.missing_since = None
            self.pcm_watchdog = PcmWatchdog()
        self._bt_observed_route = route
        eligible = route is not None
        inactive = self.active_dac and self.active_dac.state.lower() in ("idle", "suspended", "error")
        stalled = self.output_watchdog.observe(
            eligible=bool(eligible and self.audio.bluetooth_running and inactive),
            running=False, graph_at=self.audio.graph_time, now=now)
        missing = self.watchdog.observe(
            eligible=eligible, running=self.audio.bluetooth_running,
            graph_at=self.audio.graph_time, now=now,
        )
        check_pcm = eligible and self.audio.bluetooth_running and not inactive
        frozen = self.pcm_watchdog.observe(self.active_dac if check_pcm else None, now, self.audio.graph_time)
        diverted = self.link_watchdog.observe(
            eligible=eligible and self.audio.output_link(self.active_dac, now) == "diverted",
            running=False, graph_at=self.audio.graph_time, now=now)
        self._bt_fault = stalled or missing or frozen or diverted
        busy = self._bt_recovery_task and not self._bt_recovery_task.done()
        status = ("recovering" if busy else "wrong_output" if diverted else "pcm_stalled" if frozen else "output_stalled" if stalled else "missing" if self._bt_fault else
                  "offline" if not connected else "running" if self.audio.bluetooth_running else
                  "active" if snap["transport_active"] else "idle")
        self.watchdog.record(status, self.audio.bluetooth_codec)
        if busy or self._closing or self._bt_manual:
            return
        if self._bt_startup_at and now >= self._bt_startup_at:
            address = self.state.settings.get("bt_startup")
            allowed = (address and not connected and self.arbiter.mode != "nextcloud"
                       and not self.player.playing and not self.inputs.kind and not self._testing)
            ready = any(d.get("address") == address and d.get("paired") and d.get("trusted")
                        for d in snap["devices"])
            if allowed and not ready and now < self._bt_startup_deadline:
                self._bt_startup_at = now + 2
            else:
                self._bt_startup_at = 0
            if allowed and ready:
                self._bt_recovery_task = asyncio.create_task(
                    self._restore_bt(address, False, self._bt_user_revision))
                return
        if (self._bt_fault and self.state.settings.get("bt_recovery") is True
                and len(connected) == 1 and connected[0].get("paired") and connected[0].get("trusted")
                and now - self.watchdog.last_attempt >= 180):
            self.watchdog.last_attempt = now
            if stalled or frozen or diverted:
                self._bt_recovery_task = asyncio.create_task(self._repair_bt_output(self._bt_user_revision))
                return
            self._bt_recovery_task = asyncio.create_task(
                self._restore_bt(connected[0]["address"], True, self._bt_user_revision))

    def _cancel_bt_retry(self) -> None:
        self._bt_startup_at = 0
        self._bt_user_revision += 1

    async def _restore_bt(self, address: str, reconnect: bool, revision: int) -> None:
        try:
            if self._closing or revision != self._bt_user_revision:
                return
            if reconnect:
                if self.audio.bluetooth_running or not self._bt_recovery_current(address):
                    return
                log.warning("BT route missing, retrying A2DP connection")
                if not await self.bluetooth.disconnect(address):
                    return
            # A manual action may already have finished while BlueZ was disconnecting.
            if (revision == self._bt_user_revision and not self._bt_manual
                    and not self._closing and not self.bluetooth.connected
                    and any(d.get("address") == address and d.get("trusted") and d.get("paired")
                            for d in self.bluetooth.devices)
                    and self.arbiter.mode != "nextcloud" and not self.player.playing):
                await self.bluetooth.connect(address)
        except Exception as exc:
            log.warning("BT recovery failed: %s", redact(exc))
        finally:
            self.notify()

    def bluetooth_snapshot(self) -> dict:
        snapshot = self.bluetooth.snapshot()
        snapshot.update({
            "enabled": self.config.enabled("bluetooth"),
            "node_running": self.audio.bluetooth_running,
            "output_link": self.audio.output_link(self.active_dac, time.monotonic()),
            "pcm_state": self.pcm_watchdog.state,
            "health": self.watchdog.last_state, "fault": self._bt_fault,
            "auto_reconnect": self.state.settings["bt_recovery"],
            "startup": self.state.settings["bt_startup"],
        })
        snapshot["codec"] = self.audio.bluetooth_codec if snapshot.get("connected") else None
        snapshot["codec_policy"] = self.codec_policy.selected
        snapshot["codec_options"] = self.codec_policy.options
        return snapshot

    async def set_bluetooth_codec(self, codec: str) -> dict:
        self._require_bluetooth()
        self._bt_manual += 1
        try:
            await self.codec_policy.apply(codec)
        except ValueError as exc:
            raise ApiError(str(exc), 400) from exc
        except RuntimeError as exc:
            raise ApiError(str(exc), 503) from exc
        except OSError as exc:
            raise ApiError("Не удалось записать настройку WirePlumber", 503) from exc
        finally:
            self._bt_manual -= 1
            self.notify()
        return self.bluetooth_snapshot()

    async def bluetooth_start_pairing(self, seconds: int = 120) -> dict:
        self._require_bluetooth()
        self._cancel_bt_retry()
        await self.bluetooth.start_pairing(seconds)
        self.notify()
        return self.bluetooth_snapshot()

    async def bluetooth_action(self, action: str, address: str = "") -> dict:
        self._require_bluetooth()
        self._cancel_bt_retry()
        self._bt_manual += 1
        try:
            return await self._bluetooth_command(action, address)
        finally:
            self._bt_manual -= 1

    async def _bluetooth_command(self, action: str, address: str) -> dict:
        if action == "reconnect":
            if not any(d.get("address") == address and d.get("connected") and d.get("paired")
                       for d in self.bluetooth.devices):
                raise ApiError("Выберите подключённое сопряжённое устройство", 409)
            if not await self.bluetooth.disconnect(address) or not await self.bluetooth.connect(address):
                raise ApiError("Не удалось переподключить устройство", 409)
        elif action == "disconnect":
            if not address:
                raise ApiError("Не указан адрес устройства")
            await self.bluetooth.disconnect(address)
        elif action == "forget":
            if not address:
                raise ApiError("Не указан адрес устройства")
            await self.bluetooth.forget(address)
        elif action == "connect":
            if not address:
                raise ApiError("Не указан адрес устройства")
            await self.bluetooth.connect(address)
        elif action in ("play", "pause", "next", "previous"):
            ok = await self.bluetooth.avrcp(action)
            if not ok:
                raise ApiError("Телефон не поддерживает AVRCP", 409)
        elif action == "end_pairing":
            await self.bluetooth.end_pairing()
        else:
            raise ApiError("Неизвестное действие Bluetooth")
        await self._source_tick()
        self.notify()
        return self.bluetooth_snapshot()

    # ------------------------------------------------------------------ snapshots
    def _silence_notices(self) -> list[str]:
        notices: list[str] = []
        if self.active_dac is None:
            notices.append("no_dac")
        if self.state.settings.get("muted"):
            notices.append("muted")
        if self.preferred_missing:
            notices.append("preferred_missing")
        if self.route_error:
            notices.append("route_error")
        if (self.nextcloud and self.nextcloud.status == "offline"
                and (not self.player.current or self.player.current.source == "nextcloud")):
            notices.append("nextcloud_offline")
        if self.active_source == "bluetooth" and not self._bt_streaming:
            notices.append("bluetooth_idle")
        elif self.active_source == "bluetooth" and self._bt_streaming:
            notices.append("bluetooth_active")
        if self.active_source == "nextcloud":
            if not self.player.current:
                notices.append("queue_empty")
            elif not self.player.playing:
                notices.append("paused")
        if self.player.last_error:
            notices.append("playback_error")
        if not self.ready:
            notices.append("starting")
        return notices

    def snapshot(self) -> dict:
        nc = self.nextcloud.sanitized() if self.nextcloud else {
            "configured": False,
            "status": "unconfigured",
            "error": self.nextcloud_error,
            "server": "",
            "version": "",
            "auth": "",
            "username": self.nextcloud_settings().get("username", ""),
            "last_check": 0,
        }
        bt = self.bluetooth_snapshot()
        bt["streaming"] = self._bt_streaming
        bt["connected"] = bool(bt.get("connected"))
        interruption = self.arbiter.interruption
        continue_available = bool(
            interruption and not self.player.playing and self.player.queue and self.active_dac
        )
        snapshot = {
            "app": "vega",
            "modules": {name: self.config.enabled(name) for name in
                        features.LABELS},
            "version": __version__,
            "ready": self.ready,
            "setup": self.auth.configured,
            "source": {
                "mode": self.arbiter.mode,
                "active": self.active_source,
                "configured_mode": self.state.settings.get("source_mode", "auto"),
            },
            "player": self.player.snapshot(),
            "lyrics": True,
            "output": self.devices_snapshot(),
            "music": self.music_snapshot(),
            "index_status": self.index_status,
            "index_hours": self.state.settings.get("index_hours", 0),
            "controller_scope": self.state.settings.get("controller", {}).get("scope", "off"),
            "sleep_until": int(self.sleep_until),
            "volume": {
                "max": self.state.settings["max_volume"],
                "percent": int(self.state.settings.get("volume", 40)),
                "effective": self.audio.volume_percent(),
                "muted": bool(self.state.settings.get("muted", False)),
            },
            "bluetooth": bt,
            "nextcloud": nc,
            "smb": self.smb.snapshot(),
            "usb": self.usb.snapshot(),
            "webdav": self.webdav.snapshot(),
            "yandex": self.yandex_snapshot() if self.config.enabled("yandex") else {"enabled":False},
            "interruption": {
                "available": continue_available,
                "reason": (interruption or {}).get("reason"),
                "position": (interruption or {}).get("position"),
            },
            "notices": self._silence_notices(),
            "queue_revision": self.player.revision,
            "queue_length": len(self.player.queue),
            "server_time": int(time.time()),
        }
        snapshot["signal_flow"] = []
        snapshot["signal_details"] = signal_details(snapshot, self.state.settings["replaygain"], snapshot["signal_flow"])
        return snapshot

    def queue_snapshot(self) -> dict:
        return {
            "tracks": [t.to_json() for t in self.player.queue],
            "index": self.player.index,
            "revision": self.player.revision,
            "repeat": self.player.repeat,
            "shuffle": self.player.shuffle,
        }

    def notify(self) -> None:
        if self._closing:
            return
        try:
            self._dirty.set()
        except RuntimeError:
            pass

    async def _broadcast_loop(self) -> None:
        while True:
            await self._dirty.wait()
            self._dirty.clear()
            await asyncio.sleep(0.12)
            if not self._subscribers and not self.display:
                continue
            payload = self.snapshot()
            if self.display:
                try:
                    self.display.update(payload)
                except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
                    log.warning("Invalid OLED data: %s", type(exc).__name__)
            if not self._subscribers:
                continue
            text = __import__("json").dumps(payload, ensure_ascii=False, separators=(",", ":"))
            if text == self._last_payload:
                continue
            self._last_payload = text
            dead = []
            for queue in list(self._subscribers):
                try:
                    queue.put_nowait(text)
                except asyncio.QueueFull:
                    try:
                        queue.get_nowait()
                        queue.put_nowait(text)
                    except Exception:
                        dead.append(queue)
                except Exception:
                    dead.append(queue)
            for queue in dead:
                self._subscribers.discard(queue)

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    # ------------------------------------------------------------------ library
    def scope(self, source: str) -> str:
        if source == "yandex" and self.config.enabled(source) and self.yandex.scope:
            return self.yandex.scope
        if source == "webdav":
            if not self.webdav.configured:
                raise ApiError("Подключите WebDAV", 409)
            return self.collection.scope(self.state.secret, source, self.webdav.config)
        if source == "podcast":
            return self.collection.scope(self.state.secret, source, {})
        if source == "usb":
            if not self.usb.configured:
                raise ApiError("USB-накопитель не настроен", 409)
            return self.collection.scope(self.state.secret, source, self.usb.volume.settings)
        if source not in ("nextcloud", "smb"):
            raise ApiError("Неизвестный источник")
        return self.collection.scope(self.state.secret, source, self.state.settings[source])

    def _scheduled_index(self, now: float) -> None:
        hours = self.state.settings.get("index_hours", 0)
        if not hours or (self._index_task and not self._index_task.done()):
            return
        if self.player.playing or self.inputs.kind or self._bt_streaming:
            return
        for source, client in (("nextcloud", self.nextcloud), ("smb", self.smb), ("usb", self.usb), ("webdav", self.webdav)):
            if not self.config.enabled(source):
                continue
            if source == "usb" and not self.usb.snapshot()["mounted"]:
                continue
            if client and client.configured and now >= self.index_due.setdefault(source, now + 60):
                self.index_library(source)
                break

    def index_library(self, source: str) -> None:
        if source in features.LABELS and not self.config.enabled(source):
            raise ApiError(f"Модуль {features.LABELS[source]} отключён", 409)
        if source not in ("nextcloud", "smb", "usb", "webdav"):
            raise ApiError("Нет индекса для этого источника")
        scope = self.scope(source)
        if self._index_task and not self._index_task.done():
            raise ApiError("Индекс уже обновляется", 409)
        self.index_due[source] = time.monotonic() + self.state.settings.get("index_hours", 0) * 3600
        self.index_status = "Обновление…"
        self._index_task = asyncio.create_task(self._index_library(source, scope))
        self.notify()

    async def _index_library(self, source: str, scope: str) -> None:
        if source == "webdav":
            fetch = webdav.DavCatalog(self.webdav, indexing=True).tracks
        else:
            fetch = {"nextcloud": self.library_tracks, "smb": self.smb_tracks, "usb": self.usb_tracks}[source]
        generation = time.time_ns()
        offset = 0
        seen = set()
        try:
            while True:
                result = await fetch(offset, 100)
                items = result["items"]
                if self.scope(source) != scope:
                    raise ApiError("Настройки изменились")
                if items:
                    page = hash(tuple(song["id"] for song in items))
                    if page in seen:
                        raise ApiError("Источник повторяет страницу")
                    seen.add(page)
                    await asyncio.to_thread(self.collection.save, scope, items, "index", generation)
                    offset += len(items)
                if not items or not result.get("has_more"):
                    break
                if offset % 1000 == 0:
                    self.index_status = f"{source} · {offset}…"
                    self.notify()
                await asyncio.sleep(0.1)
            await asyncio.to_thread(self.collection.finish, scope, generation)
            self.index_status = f"{source} · {offset} треков"
        except Exception as exc:
            self.index_status = "Сбой индексации. Проверьте подключение библиотеки."
            log.warning("Library index: %s", type(exc).__name__)
        finally:
            self.notify()

    def require_nextcloud(self) -> NextcloudClient:
        if not self.nextcloud or not self.nextcloud.configured:
            raise ApiError("Nextcloud ещё не подключён", 409, code="nextcloud_unconfigured")
        return self.nextcloud

    async def library_tracks(self, offset: int, limit: int) -> dict:
        client = self.require_nextcloud()
        try:
            tracks = await client.all_tracks(offset, limit)
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {"items": [t.to_json() for t in tracks], "offset": offset, "limit": limit, "has_more": len(tracks) == limit}

    async def library_albums(self, offset: int, limit: int) -> dict:
        client = self.require_nextcloud()
        try:
            albums = await client.albums(offset, limit)
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {"items": [a.to_json() for a in albums], "offset": offset, "limit": limit, "has_more": len(albums) == limit}

    async def library_artists(self, offset: int, limit: int) -> dict:
        client = self.require_nextcloud()
        try:
            artists = await client.artists(offset, limit + 1)
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {
            "items": [a.to_json() for a in artists[:limit]],
            "offset": offset,
            "limit": limit,
            "has_more": len(artists) > limit,
        }

    async def library_artist(self, artist_id: str) -> dict:
        client = self.require_nextcloud()
        try:
            root, albums = await client.artist(artist_id)
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {
            "id": artist_id,
            "name": str(root.get("name") or ""),
            "albums": [a.to_json() for a in albums],
        }

    async def library_album(self, album_id: str) -> dict:
        client = self.require_nextcloud()
        try:
            album, tracks = await client.album(album_id)
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {"album": album.to_json(), "tracks": [t.to_json() for t in tracks]}

    async def library_playlists(self) -> dict:
        client = self.require_nextcloud()
        try:
            playlists = await client.playlists()
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {"items": [p.to_json() for p in playlists]}

    async def library_playlist(self, playlist_id: str) -> dict:
        client = self.require_nextcloud()
        try:
            playlist, tracks = await client.playlist(playlist_id)
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {"playlist": playlist.to_json(), "tracks": [t.to_json() for t in tracks]}

    async def library_search(self, query: str) -> dict:
        client = self.require_nextcloud()
        try:
            result = await client.search(query)
        except NextcloudError as exc:
            raise self._nc_api_error(exc) from exc
        return {
            "tracks": [t.to_json() for t in result["tracks"]],
            "albums": [a.to_json() for a in result["albums"]],
            "artists": result["artists"],
        }

    def _nc_api_error(self, exc: NextcloudError) -> ApiError:
        status = 502
        if exc.code in (10, 40, 44):
            status = 401
        return ApiError(exc.message, status, hint=exc.hint, code=str(exc.code))

    async def cover(self, cover_id: str, size: int) -> tuple[bytes, str]:
        if cover_id.startswith("ym-art-"):
            if not self.config.enabled("yandex"):
                raise ApiError("Яндекс Музыка отключена",409)
            try:
                return await self.yandex.cover(cover_id[7:],size),"image/jpeg"
            except Exception:
                raise ApiError("Обложка Яндекс Музыки недоступна",404) from None
        if cover_id.startswith("dav-art-"):
            try:
                return await self.webdav.cover(cover_id[8:], size), "image/jpeg"
            except Exception as exc:
                raise ApiError("Обложка WebDAV недоступна", 404) from exc
        if cover_id.startswith("podcast-art-"):
            try:
                return await self.podcasts.cover(cover_id[12:], size), "image/jpeg"
            except Exception as exc:
                raise ApiError("Обложка подкаста недоступна", 404) from exc
        if cover_id.startswith(("smb-art-", "usb-art-")):
            library = self.usb if cover_id.startswith("usb-art-") else self.smb
            try:
                return await library.cover(cover_id,size), "image/jpeg"
            except SmbError as exc:
                raise ApiError("Обложка недоступна",404) from exc
        if cover_id.startswith("bt-art-"):
            if cover_id == self.bt_art.cover_id and self.bt_art.data:
                return self.bt_art.data, "image/jpeg"
            raise ApiError("Обложка Bluetooth недоступна", 404)
        client = self.require_nextcloud()
        try:
            return await client.cover(cover_id, size)
        except NextcloudError as exc:
            raise ApiError("Обложка недоступна", 404, hint=exc.message) from exc

    # ------------------------------------------------------------------ diagnostics
    def settings_snapshot(self) -> dict:
        return {
            "nextcloud": self.nextcloud_settings(),
            "smb": self.smb.public_settings(),
            "webdav": self.webdav.public_settings(),
            "replaygain": self.state.settings.get("replaygain", "off"),
            "auto_resume_nextcloud": bool(self.state.settings.get("auto_resume_nextcloud", True)),
            "source_mode": self.state.settings.get("source_mode", "auto"),
            "volume": int(self.state.settings.get("volume", 40)),
            "muted": bool(self.state.settings.get("muted", False)),
            "bt_name": self.state.settings.get("bt_name", self.config.bt_name),
            "dac_format": self.requested_dac_format(),
            "dac_rate": self.requested_dac_rate(),
            "equalizer_gains": self.equalizer_gains(),
            "output_mode": self.state.output.get("mode", "auto"),
            "preferred_uid": self.state.output.get("preferred_uid"),
        }

    def _signal_route(self) -> tuple | None:
        dac = self.active_dac
        if not dac or not self._meter_sink() or self._closing or self._testing:
            return None
        src = self.inputs.kind or self.active_source
        if self.inputs.kind:
            identity = self.inputs._proc, self.inputs.station_id
        elif src == "bluetooth":
            identity = (self._bt_user_revision, self._bt_muted, tuple(sorted(self.audio.bluetooth_nodes.items())),
                        self.bluetooth.transport_active, (self.bluetooth.player or {}).get("track"))
        else:
            identity = self.player._audio_load, self.player.index
        return (src, identity, dac.uid, dac.node_id, dac.node_name, dac.alsa_card, self.audio.eq_active,
                self.audio.eq_node_id, self.audio.volume_percent(), self.audio.route_ready)

    async def check_signal(self) -> dict:
        if self._signal_lock.locked():
            raise ApiError("Проверка уже идёт", 409)
        async with self._signal_lock:
            dac = self.active_dac
            if not dac:
                raise ApiError("Подключите USB-ЦАП", 409)
            if self.state.settings["muted"] or not self.audio.volume_percent():
                raise ApiError("Звук выключен. Проверьте общую громкость и уровень источника", 409)
            route = self._signal_route()
            if not route:
                raise ApiError("Запустите музыку и повторите проверку", 409)
            position = self.player.position
            eq = self.eq_meter if self.audio.eq_active else None
            result = await probe.measure(self.meter, eq, dac.alsa_card)
            if route != self._signal_route():
                raise ApiError("Во время проверки изменился тракт. Повторите замер", 409)
            proc, bt_ids = None, None
            if self.inputs.kind:
                source, proc = self.inputs.kind, self.inputs._proc
                activity = "приёмник запущен"
            elif self.active_source == "bluetooth":
                source = "bluetooth"
                bt_ids = set(self.audio.bluetooth_nodes)
                activity = "A2DP активен" if self.bluetooth.transport_active else "нет активного транспорта A2DP"
                if self._bt_muted:
                    activity += " · вход заглушён"
            else:
                source = self.player.current.source if self.player.current else "nextcloud"
                proc = getattr(self.player.mpv, "proc", None)
                activity = "позиция mpv меняется" if position != self.player.position else "позиция mpv не изменилась"
            names = {"yandex":"Яндекс Музыка", "webdav":"WebDAV", "podcast":"Подкасты", "nextcloud":"Nextcloud", "smb":"SMB", "usb":"USB", "bluetooth":"Bluetooth",
                     "airplay":"AirPlay", "dlna":"DLNA", "spotify":"Spotify Connect", "radio":"Радио"}
            result.update(at=int(time.time()), source=names.get(source, "Плеер"), activity=activity,
                          stream=probe.stream_info(self.audio._graph_payload, getattr(proc, "pid", None),
                                                   bt_ids, self.audio.eq_node_id if eq else dac.node_id,
                                                   time.monotonic() - self.audio.graph_time))
            result["summary"] = probe.describe(result)
            self._last_signal = result
            return result

    def diagnostics(self) -> dict:
        nc_settings = self.state.settings.get("nextcloud", {})
        nc_diag = (
            self.nextcloud.sanitized()
            if self.nextcloud
            else {
                "configured": False,
                "status": "unconfigured",
                "error": self.nextcloud_error,
            }
        )
        nc_diag = {
            **nc_diag,
            "url": redacted_url(str(nc_settings.get("url") or "")),
            "has_key": bool(nc_settings.get("api_key")),
            "username": str(nc_settings.get("username") or ""),
        }
        report = {
            "app": "vega",
            "modules": {name: self.config.enabled(name) for name in
                        features.LABELS},
            "version": __version__,
            "uptime": int(time.time() - self.started_at),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "system": system_health(self.config.state_dir),
            "bt_pcm": self.pcm_watchdog.state,
            "monitor_dbfs": self.meter.peaks if time.monotonic()-self.meter.last_frame < 2 else [],
            "oled": self.display.status if self.display else "disabled",
            "oled_test": bool(self.display and self.display.status in ("online", "asleep")),
            "audio_services": self.service_states,
            "output_fade": {"switches": self.audio.fade.count, "active": self.audio.fade.busy,
                            "restore_pending": bool(self.audio.fade.pending) and not self.audio.fade.busy,
                            "error": self.audio.fade.last_error},
            "bt_history": list(self.watchdog.history),
            "last_signal_check": self._last_signal,
            "ready": self.ready,
            "paths": {
                "state": str(self.state.dir),
                "cache": self.config.cache_dir,
                "web": self.config.web_dir,
                "mpv_socket": self.config.mpv_socket,
            },
            "output": self.devices_snapshot(),
            "player": self.player.snapshot(),
            "source": {
                "mode": self.arbiter.mode,
                "active": self.active_source,
                "bt_streaming": self._bt_streaming,
                "bt_muted": self._bt_muted,
            },
            "nextcloud": nc_diag,
            "bluetooth": self.bluetooth_snapshot(),
            "smb": self.smb.snapshot(),
            "usb": self.usb.snapshot(),
            "webdav": self.webdav.snapshot(),
            "yandex": self.yandex_snapshot() if self.config.enabled("yandex") else {"enabled":False},
            "queue": {"length": len(self.player.queue), "revision": self.player.revision},
            "notices": self._silence_notices(),
        }
        report["summary"] = health_lines(report)
        return report
