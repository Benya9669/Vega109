from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from dataclasses import replace
from typing import Awaitable, Callable, Optional
from urllib.parse import urlsplit

from .model import Track
from .mpv import AudioInfo, MpvClient, MpvError
from .state import redact

log = logging.getLogger("vega.player")

StreamUrlProvider = Callable[[Track], Awaitable[str]]
ChangeCallback = Callable[[], None]


class PlaybackEngine:
    def __init__(
        self,
        state,
        socket_path: str,
        stream_url_provider: StreamUrlProvider,
        *,
        on_change: Optional[ChangeCallback] = None,
        before_play: Optional[Callable[[str], Awaitable[None]]] = None,
        check_usb: Optional[Callable[[], Awaitable[bool]]] = None,
    ):
        self.state = state
        self.stream_url_provider = stream_url_provider
        self.on_change = on_change
        self.before_play = before_play
        self.check_usb = check_usb
        self.mpv: Optional[MpvClient] = None
        self.socket_path = socket_path
        self.queue: list[Track] = []
        self.index = 0
        self.position = 0.0
        self.duration = 0.0
        self.playing = False
        self.wanted_playing = False
        self.loaded = False
        self.last_error: Optional[str] = None
        self._poll_task: asyncio.Task | None = None
        self._event_task: asyncio.Task | None = None
        self._last_notify = 0.0
        self._last_save = 0.0
        self.retry_at = 0.0
        self._retry_track: Track | None = None
        self._retries = 0
        self._ignore_end_until = 0.0
        self._shuffle_order: list[int] = []
        self._shuffle_pos = 0
        self._lock = asyncio.Lock()
        self._load_lock = asyncio.Lock()
        self._events: asyncio.Queue[dict] = asyncio.Queue()
        self._audio_track: Track | None = None
        self._audio_load = 0
        self._queued: tuple[Track, str, int] | None = None
        self._handoff: int | None = None
        self._mpv_audio = AudioInfo()
        self._late_bitrate_pending = False
        self._stream_token: str | None = None
        self._stream_audio = AudioInfo()
        self._restore()

    def _restore(self) -> None:
        self.queue = []
        for item in self.state.queue:
            try:
                track = Track.from_json(item)
                if track.id:
                    self.queue.append(track)
            except Exception:
                continue
        player = self.state.player
        try:
            self.index = int(player.get("index", 0))
        except (TypeError, ValueError):
            self.index = 0
        if self.queue:
            self.index = max(0, min(len(self.queue) - 1, self.index))
        else:
            self.index = 0
        self.position = max(0.0, float(player.get("position", 0) or 0))
        self.playing = False
        self.wanted_playing = False
        self.loaded = False
        if self.queue and self.current:
            self.duration = self.current.duration
        if self.shuffle:
            self._rebuild_shuffle()

    @property
    def current(self) -> Optional[Track]:
        if not self.queue:
            return None
        if 0 <= self.index < len(self.queue):
            return self.queue[self.index]
        return None

    @property
    def repeat(self) -> str:
        return str(self.state.player.get("repeat", "off"))

    @property
    def shuffle(self) -> bool:
        return bool(self.state.player.get("shuffle", False))

    @property
    def revision(self) -> int:
        return int(self.state.player.get("revision", 0) or 0)

    def snapshot(self) -> dict:
        current = self.current
        return {
            "playing": self.playing,
            "wanted_playing": self.wanted_playing,
            "position": round(self.position, 2),
            "duration": round(self.duration or (current.duration if current else 0), 2),
            "track": current.to_json() if current else None,
            "audio_info": self._audio_snapshot(current),
            "pcm": ({"decoder": self._mpv_audio.decoder, "output": self._mpv_audio.output}
                    if self.loaded and current and current is self._audio_track else {}),
            "queue_length": len(self.queue),
            "queue_revision": self.revision,
            "index": self.index,
            "repeat": self.repeat,
            "shuffle": self.shuffle,
            "loaded": self.loaded,
            "prefetched": self._queued is not None,
            "retrying": bool(self.retry_at),
            "cache_seconds": getattr(self.mpv, "cache_seconds", 60),
            "error": self.last_error,
        }

    def _audio_snapshot(self, track: Track | None) -> dict:
        mpv = self._mpv_audio if track is self._audio_track else AudioInfo()
        stream = self._stream_audio if track is self._audio_track else AudioInfo()
        format_name = stream.format or mpv.format
        suffix = track.suffix.strip().lstrip(".").upper() if track else ""
        if format_name == "PCM" and suffix in {"WAV", "WAVE", "AIFF", "AIF", "AIFC"}:
            format_name = suffix
        source = track
        if (
            track and track.source == "nextcloud" and format_name
            and suffix in {"FLAC", "MP3", "OPUS", "ALAC", "AAC"}
            and format_name != suffix
        ):
            # Library metadata describes the original file. A server may transcode it.
            source = None
        return {
            "format": format_name or suffix or None,
            "bit_depth": stream.bit_depth or mpv.bit_depth or (source.bit_depth if source else None),
            "bitrate": mpv.bitrate or (source.bitrate if source else None),
            "sample_rate": stream.sample_rate or mpv.sample_rate or (source.sample_rate if source else None),
        }

    def _reset_audio_info(self, track: Track | None = None) -> None:
        self._audio_load += 1
        self._handoff = None
        self._queued = None
        self._audio_track = track
        self._mpv_audio = AudioInfo()
        self._late_bitrate_pending = False
        self._stream_token = None
        self._stream_audio = AudioInfo()

    def report_stream_audio_info(self, token: str, bit_depth: int, sample_rate: int) -> None:
        if token != self._stream_token or self.current is not self._audio_track:
            return
        info = AudioInfo(format="FLAC", bit_depth=bit_depth, sample_rate=sample_rate)
        if info != self._stream_audio:
            self._stream_audio = info
            self._notify(force=True)

    def _is_current_load(self, audio_load: int) -> bool:
        return self._audio_load == audio_load and self.current is self._audio_track

    async def _read_late_bitrate(self, mpv: MpvClient, audio_load: int) -> None:
        if not self._late_bitrate_pending or not self._is_current_load(audio_load) or self.mpv is not mpv:
            return
        # Packet statistics may be unavailable until playback has started.
        self._late_bitrate_pending = False
        bitrate = await mpv.get_audio_bitrate()
        if bitrate and self._is_current_load(audio_load) and self.mpv is mpv:
            self._mpv_audio = replace(self._mpv_audio, bitrate=bitrate)
            self._notify(force=True)

    async def start(self, pulse_sink: Optional[str] = None) -> None:
        self._reset_audio_info()
        self.mpv = MpvClient(self.socket_path)
        self.mpv.set_event_callback(self._on_mpv_event)
        try:
            await self.mpv.start()
        except Exception as exc:
            self.last_error = f"mpv не запустился: {redact(exc)}"
            log.error("%s", self.last_error)
            self.mpv = None
        self._poll_task = asyncio.create_task(self._poll_loop(), name="player-poll")
        self._event_task = asyncio.create_task(self._event_loop(), name="player-events")
        self._notify()

    async def stop(self) -> None:
        self._reset_audio_info()
        for task in (self._poll_task, self._event_task):
            if task:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        if self.mpv:
            await self.mpv.stop()
        await self._save(force=True)

    def _on_mpv_event(self, event: dict) -> None:
        if event.get("event") == "property-change" and event.get("name") == "paused-for-cache":
            if event.get("data") is True and self.playing and self.mpv:
                self._events.put_nowait({"event": "rebuffer", "client": self.mpv})
        elif event.get("event") in ("end-file", "file-loaded", "playback-restart", "idle"):
            try:
                self._events.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def _candidate(self) -> Track | None:
        cfg = self.state.settings.get("hifi", {})
        if (not cfg.get("gapless") or self.shuffle or self.repeat == "one"
                or not self.current or not self.loaded
                or (self.index + 1 >= len(self.queue) and (self.repeat != "all" or len(self.queue) < 2))
                or (self.state.settings.get("replaygain", "off") != "off"
                    and cfg.get("mode") != "direct")):
            return None
        following = self.queue[(self.index + 1) % len(self.queue)]
        # A podcast must seek before unpausing. Gapless handoff starts at zero.
        if following.source == "podcast" or (self.current and self.current.source == "podcast"):
            return None
        levels = self.state.settings.get("source_levels", {})
        if self.current and levels.get(following.source, 100) != levels.get(self.current.source, 100):
            return None
        if cfg.get("match_rate") and (not following.sample_rate
                or following.sample_rate != self._audio_snapshot(self.current)["sample_rate"]):
            return None
        return following

    async def _drop_prefetch(self) -> None:
        queued, self._queued = self._queued, None
        if queued and self.mpv and self.mpv.is_alive():
            try:
                await self.mpv.command(["playlist-clear"])
            except (MpvError, OSError, asyncio.TimeoutError):
                log.warning("Could not clear mpv prefetch")

    async def _prefetch(self) -> None:
        mpv, following, generation = self.mpv, self._candidate(), self._audio_load
        if not mpv or not following or self._queued:
            return
        try:
            url = await self.stream_url_provider(following)
            if generation != self._audio_load or self._candidate() is not following:
                return
            # Keep the current entry and only one look-ahead item.
            await mpv.command(["playlist-clear"])
            await mpv.command(["loadfile", url, "append"])
            entries = await mpv.get_property("playlist")
            if generation != self._audio_load:
                return
            if (self._candidate() is following and len(entries) == 2 and "id" in entries[0]):
                self._queued = following, url, entries[0]["id"]
            else:
                await mpv.command(["playlist-clear"])
        except Exception as exc:
            log.warning("mpv prefetch unavailable: %s", type(exc).__name__)
            if generation == self._audio_load:
                try:
                    await mpv.command(["playlist-clear"])
                except (MpvError, OSError, asyncio.TimeoutError):
                    log.warning("Could not reset mpv playlist")

    async def _increase_cache(self, mpv: MpvClient) -> None:
        # Keep the existing demuxer memory cap. Reset on a new mpv process.
        if mpv.cache_seconds >= 120:
            return
        try:
            target = min(120, mpv.cache_seconds + 30)
            await mpv.set_property("cache-secs", target)
            mpv.cache_seconds = target
            self._notify()
        except (MpvError, OSError, asyncio.TimeoutError) as exc:
            log.warning("mpv buffer: %s", redact(exc))

    async def _event_loop(self) -> None:
        while True:
            event = await self._events.get()
            if event.get("event") == "rebuffer" and event["client"] is self.mpv:
                await self._increase_cache(self.mpv)
                continue
            if event.get("event") == "end-file":
                await self._handle_end_file(event)
            elif (event.get("event") == "file-loaded" and self.mpv
                  and self._handoff == self._audio_load):
                generation, self._handoff = self._audio_load, None
                info = await self.mpv.get_audio_info()
                if self._is_current_load(generation):
                    self._mpv_audio = info
                    self._late_bitrate_pending = info.bitrate is None
                    self._notify(force=True)
                    await self._prefetch()

    async def _handle_end_file(self, event: dict) -> None:
        # A disappearing block device may look like EOF before the next hotplug tick.
        if (self.check_usb and self.current and self.current.source == "usb"
                and event.get("reason", "") in ("eof", "error", "")):
            generation = self._audio_load
            if not await self.check_usb() or generation != self._audio_load:
                return
        if (self._queued and event.get("reason") == "eof"
                and event.get("playlist_entry_id") == self._queued[2]
                and self._candidate() is self._queued[0]):
            track, url, _ = self._queued
            self._queued = None
            self.index = (self.index + 1) % len(self.queue)
            if self.before_play:
                await self.before_play(track.source)
            self.position, self.duration = 0.0, track.duration
            self.cancel_retry()
            self._reset_audio_info(track)
            self._handoff = self._audio_load
            if track.source == "nextcloud":
                self._stream_token = urlsplit(url).path.removeprefix("/internal/stream/")
            await self._save(force=True)
            self._notify(force=True)
            return
        if asyncio.get_running_loop().time() < self._ignore_end_until:
            return
        reason = str(event.get("reason", ""))
        if reason == "stop":
            return
        if reason == "error":
            if self._queued and self.mpv:
                await self._drop_prefetch()
                await self._stop_mpv()
            if self.wanted_playing and self.loaded and self.position > 0:
                self._defer_retry()
            self.last_error = ("Обрыв потока. Повторное подключение…" if self.retry_at else
                               "Не удалось воспроизвести трек")
            self._reset_audio_info()
            self.loaded = False
            self.wanted_playing = False
            self.playing = False
            self._notify()
            return
        if reason not in ("eof", ""):
            return
        if not self.wanted_playing:
            return
        track = self.current
        if track is None:
            return
        if track.source == "podcast":
            self._reset_audio_info()
            self.position = 0.0
            self.loaded = False
            await self._save(force=True)
        if self.repeat == "one":
            self.loaded = False
            await self._load_current(autoplay=True, start=0.0)
            return
        advanced = self._advance_index(1)
        if advanced:
            await self._play_index(self.index, autoplay=True, start=0.0)
        else:
            self.wanted_playing = False
            self.playing = False
            self.position = 0.0 if track.source == "podcast" else self.duration or self.position
            self.state.player["was_playing"] = False
            self.state.touch()
            self._notify()

    def _defer_retry(self) -> None:
        track = self.current
        if not track or track.source not in ("nextcloud", "smb", "podcast", "webdav", "yandex"):
            return
        if track is not self._retry_track:
            self._retries = 0
            self._retry_track = track
        if self._retries < 3:
            self.retry_at = time.monotonic() + (3, 10, 30)[self._retries]
            self._retries += 1

    def cancel_retry(self) -> None:
        self.retry_at = 0.0
        self._retries = 0
        self._retry_track = None

    async def retry_stream(self) -> None:
        if not self.retry_at or time.monotonic() < self.retry_at:
            return
        self.retry_at = 0.0
        if self.current is not self._retry_track or self.loaded:
            self.cancel_retry()
            return
        async with self._lock:
            if self.current is not self._retry_track or self.loaded:
                return
            if not await self._load_current(autoplay=True, start=self.position):
                if self.current is self._retry_track:
                    self._defer_retry()
                    self._notify(force=True)

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(0.7 if (self.playing or self.wanted_playing) else 2.0)
            mpv = self.mpv
            audio_load = self._audio_load
            if not mpv or not mpv.is_alive():
                if mpv and mpv.proc and mpv.proc.returncode is not None:
                    self.last_error = "mpv остановился"
                    if self._audio_track is not None:
                        self._reset_audio_info()
                    self.playing = False
                    self._notify()
                continue
            if not self.loaded or not self.wanted_playing:
                continue
            changed = False
            try:
                pos = await mpv.get_property("time-pos", timeout=2)
                if not self._is_current_load(audio_load):
                    continue
                if isinstance(pos, (int, float)):
                    if abs(float(pos) - self.position) > 0.05:
                        self.position = max(0.0, float(pos))
                        changed = True
                dur = await mpv.get_property("duration", timeout=2)
                if not self._is_current_load(audio_load):
                    continue
                if isinstance(dur, (int, float)) and float(dur) > 0:
                    if abs(float(dur) - self.duration) > 0.1:
                        self.duration = float(dur)
                        changed = True
                paused = await mpv.get_property("pause", timeout=2)
                idle = await mpv.get_property("idle-active", timeout=2)
                if not self._is_current_load(audio_load) or not self.wanted_playing:
                    continue
                playing = bool(self.loaded and paused is False and idle is False)
                if playing != self.playing:
                    self.playing = playing
                    changed = True
            except (MpvError, Exception):
                continue
            if self._late_bitrate_pending and playing and isinstance(pos, (int, float)) and pos >= 0.25:
                await self._read_late_bitrate(mpv, audio_load)
            now = time.time()
            if changed:
                self._notify(force=now - self._last_notify >= 0.9)
                await self._save()
            elif now - self._last_save > 3 and self.playing:
                await self._save()

    def _notify(self, force: bool = False) -> None:
        if self.on_change:
            now = time.time()
            if force or now - self._last_notify > 0.2:
                self._last_notify = now
                try:
                    self.on_change()
                except Exception as exc:
                    log.warning("player change callback failed: %s", redact(exc))

    def _bookmark(self) -> None:
        track = self.current
        if not track or track.source != "podcast" or len(track.id) != 32:
            return
        positions = self.state.player.setdefault("podcast_positions", {})
        positions.pop(track.id, None)
        if math.isfinite(self.position) and self.position > .2:
            positions[track.id] = round(self.position, 3)
        while len(positions) > 500:
            del positions[next(iter(positions))]
        self.state.touch()

    def podcast_position(self, track_id: str) -> float:
        if self.current and self.current.source == "podcast" and self.current.id == track_id:
            return self.position
        return self.state.player.get("podcast_positions", {}).get(track_id, 0.0)

    def _start_position(self) -> float:
        track = self.current
        if track and track.source == "podcast":
            return self.state.player.get("podcast_positions", {}).get(track.id, 0.0)
        return 0.0

    async def _save(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_save < 1.5:
            return
        self._last_save = now
        self._bookmark()
        self.state.player["index"] = self.index
        self.state.player["position"] = round(self.position, 3)
        self.state.player["was_playing"] = self.playing
        self.state.touch()

    def _persist_queue(self) -> None:
        self.state.player["revision"] = self.revision + 1
        self.state.queue = [t.to_json() for t in self.queue]
        self.state.player["index"] = self.index
        self.state.player["position"] = round(self.position, 3)
        self.state.player["repeat"] = self.repeat
        self.state.player["shuffle"] = self.shuffle
        self.state.player["was_playing"] = self.playing
        self.state.touch_queue()
        self.state.touch()
        self._notify()

    async def ensure_mpv(self) -> bool:
        if self.mpv is not None and self.mpv.is_alive():
            return True
        if self.mpv is not None:
            try:
                await self.mpv.stop()
            except Exception:
                pass
        self.mpv = MpvClient(self.socket_path)
        self.mpv.set_event_callback(self._on_mpv_event)
        try:
            await self.mpv.start()
            return True
        except Exception as exc:
            self.mpv = None
            self.last_error = f"mpv не запустился: {redact(exc)}"
            self._notify()
            return False

    async def _load_current(self, *, autoplay: bool, start: Optional[float] = None) -> bool:
        track = self.current
        if track is None:
            return False
        self._reset_audio_info(track)
        audio_load = self._audio_load
        # The file-loaded event and audio properties belong to the same loadfile command.
        async with self._load_lock:
            if not self._is_current_load(audio_load) or not await self.ensure_mpv():
                return False
            assert self.mpv is not None
            mpv = self.mpv
            try:
                url = await self.stream_url_provider(track)
                if not self._is_current_load(audio_load):
                    return False
                self._ignore_end_until = asyncio.get_running_loop().time() + 0.8
                await self._apply_replaygain(track)
                if not self._is_current_load(audio_load):
                    return False
                if track.source == "nextcloud":
                    path = urlsplit(url).path
                    prefix = "/internal/stream/"
                    if path.startswith(prefix):
                        self._stream_token = path.removeprefix(prefix) or None
                if autoplay and self.before_play:
                    await self.before_play(track.source)
                    if not self._is_current_load(audio_load):
                        return False
                opts = {"podcast_mp3": True} if track.source == "podcast" and track.suffix == "mp3" else {}
                await mpv.load(url, start=self.position if start is None else start, pause=not autoplay, **opts)
            except Exception as exc:
                if not self._is_current_load(audio_load):
                    return False
                self._reset_audio_info()
                self.last_error = f"Ошибка воспроизведения: {redact(exc)}"
                self.loaded = False
                self.playing = False
                self.wanted_playing = False
                log.warning("%s", self.last_error)
                self._notify(force=True)
                return False

            if not self._is_current_load(audio_load):
                return False
            self.loaded = True
            self.duration = track.duration
            self.playing = autoplay
            self.wanted_playing = autoplay
            self.last_error = None
            self.state.player["was_playing"] = autoplay
            self._notify(force=True)
            audio = await mpv.get_audio_info()
            if not self._is_current_load(audio_load):
                return False
            if audio != self._mpv_audio:
                self._mpv_audio = audio
                self._notify(force=True)
            self._late_bitrate_pending = self._audio_snapshot(track)["bitrate"] is None
            await self._prefetch()
            return True

    async def _apply_replaygain(self, track: Track) -> None:
        if not self.mpv:
            return
        mode = str(self.state.settings.get("replaygain", "off"))
        if self.state.settings.get("hifi", {}).get("mode") == "direct":
            mode = "off"
        rg = track.replay_gain or {}
        gain = None
        peak: Optional[float] = None
        if mode == "track":
            gain = rg.get("track_gain")
            peak = rg.get("track_peak")
        elif mode == "album":
            gain = rg.get("album_gain")
            peak = rg.get("album_peak")
        try:
            if mode in ("track", "album") and gain is not None:
                # OpenSubsonic exposed the gain values.  Apply them ourselves
                # and keep mpv's tag-based ReplayGain disabled to avoid double
                # amplification.
                await self.mpv.set_property("replaygain", "no")
                value = float(gain)
                if peak:
                    try:
                        peak_float = float(peak)
                        if peak_float > 0:
                            value = min(value, -20.0 * math.log10(peak_float))
                    except (TypeError, ValueError):
                        pass
                value = max(-30.0, min(12.0, value))
                volume = min(200.0, 100.0 * (10.0 ** (value / 20.0)))
                await self.mpv.set_property("volume", round(volume, 2))
            elif mode in ("track", "album"):
                # The API had no gain values; let mpv read ReplayGain tags
                # from the original FLAC stream.
                await self.mpv.set_property("volume", 100)
                await self.mpv.set_property("replaygain", mode)
            else:
                await self.mpv.set_property("volume", 100)
                await self.mpv.set_property("replaygain", "no")
        except Exception:
            pass

    async def play(self) -> bool:
        self.cancel_retry()
        async with self._lock:
            if not self.queue:
                self.last_error = "Очередь пуста"
                self._notify(force=True)
                return False
            if not self.loaded:
                return await self._load_current(autoplay=True, start=self.position)
            if not self.mpv or not self.mpv.is_alive():
                if not await self.ensure_mpv():
                    return False
                self.loaded = False
                return await self._load_current(autoplay=True, start=self.position)
            try:
                if self.before_play and self.current:
                    await self.before_play(self.current.source)
                await self.mpv.set_property("pause", False)
                self.playing = True
                self.wanted_playing = True
                self.last_error = None
                self._notify(force=True)
                return True
            except Exception as exc:
                self.last_error = redact(exc)
                return False

    async def usb_removed(self) -> None:
        await self.release_source("usb", "Подключите USB-накопитель и нажмите «Играть»")

    async def release_source(self, source: str, message: str) -> None:
        """Release stale streams without advancing the mixed queue."""
        async with self._lock:
            if self.current and self.current.source == source and (self.loaded or self.wanted_playing or self.retry_at):
                self.cancel_retry()
                self.loaded = self.wanted_playing = self.playing = False
                await self._stop_mpv()
                self.last_error = message
                await self._save(force=True)
                self._notify(force=True)
            elif self._queued and self._queued[0].source == source:
                await self._drop_prefetch()

    async def pause(self) -> None:
        self.cancel_retry()
        async with self._lock:
            if self.mpv and self.loaded:
                try:
                    await self.mpv.set_property("pause", True)
                except Exception:
                    pass
                self.playing = False
                self.wanted_playing = False
                await self._save(force=True)
                self._notify(force=True)

    async def toggle(self) -> bool:
        if self.playing:
            await self.pause()
            return False
        return await self.play()

    async def seek(self, position: float) -> None:
        self.cancel_retry()
        position = max(0.0, float(position))
        self.position = position
        if self.mpv and self.loaded:
            try:
                await self.mpv.command(["seek", position, "absolute+exact"], timeout=5)
            except Exception:
                pass
        self._bookmark()
        self.state.player["position"] = position
        self.state.touch()
        self._notify(force=True)

    async def _play_index(self, index: int, *, autoplay: bool, start: float = 0.0) -> bool:
        self.cancel_retry()
        if not self.queue:
            return False
        self.index = max(0, min(len(self.queue) - 1, index))
        self.position = self._start_position() if self.current.source == "podcast" else max(0.0, start)
        self.loaded = False
        await self._save(force=True)
        return await self._load_current(autoplay=autoplay, start=self.position)

    async def play_tracks(self, tracks: list[Track], start_index: int = 0, *, autoplay: bool = True,
                          start: float = 0) -> bool:
        self.cancel_retry()
        tracks = [t for t in tracks if t.id]
        if not tracks:
            return False
        self._bookmark()
        self.queue = tracks
        self._reset_audio_info()
        self.index = max(0, min(len(tracks) - 1, int(start_index)))
        self.position = start if start > 0 else self._start_position()
        self.loaded = False
        self._rebuild_shuffle()
        self._persist_queue()
        return await self._load_current(autoplay=autoplay, start=self.position)

    async def play_index(self, index: int, *, autoplay: bool = True) -> bool:
        if not self.queue:
            return False
        self._bookmark()
        if self.shuffle:
            self._rebuild_shuffle(explicit=index)
        return await self._play_index(index, autoplay=autoplay, start=0.0)

    async def add(self, tracks: list[Track]) -> None:
        tracks = [t for t in tracks if t.id]
        if not tracks:
            return
        was_empty = not self.queue
        self.queue.extend(tracks)
        if was_empty:
            self.index = 0
            self.position = self._start_position()
        if self.shuffle:
            self._rebuild_shuffle()
        self._persist_queue()

    def extend_station(self, tracks: list[Track]) -> None:
        # Keep a rolling history. Existing mpv entries still refer to the same objects.
        if self.shuffle or not tracks:
            return
        trim = max(0, self.index - 100)
        del self.queue[:trim]
        self.index -= trim
        self.queue.extend(tracks)
        self._persist_queue()

    async def play_next(self, track: Track) -> None:
        await self._drop_prefetch()
        if not track.id:
            return
        if not self.queue:
            self.queue = [track]
            self.index = 0
            self.position = self._start_position()
        else:
            insert_at = min(len(self.queue), self.index + 1)
            self.queue.insert(insert_at, track)
        if self.shuffle:
            self._rebuild_shuffle()
        self._persist_queue()

    async def remove(self, index: int) -> None:
        await self._drop_prefetch()
        if not (0 <= index < len(self.queue)):
            return
        self._bookmark()
        was_current = index == self.index
        self.queue.pop(index)
        if not self.queue:
            self.index = 0
            self.position = 0.0
            self.loaded = False
            self.playing = False
            self.wanted_playing = False
            await self._stop_mpv()
        elif index < self.index:
            self.index -= 1
        elif was_current:
            self.index = min(self.index, len(self.queue) - 1)
            self.loaded = False
            self.position = self._start_position()
            self.playing = False
            self.wanted_playing = False
            await self._stop_mpv()
        if self.shuffle:
            self._rebuild_shuffle()
        self._persist_queue()

    async def move(self, from_index: int, to_index: int) -> None:
        await self._drop_prefetch()
        if not (0 <= from_index < len(self.queue)):
            return
        to_index = max(0, min(len(self.queue) - 1, int(to_index)))
        if from_index == to_index:
            return
        current = self.current
        track = self.queue.pop(from_index)
        self.queue.insert(to_index, track)
        if current is not None:
            try:
                self.index = self.queue.index(current)
            except ValueError:
                pass
        if self.shuffle:
            self._rebuild_shuffle()
        self._persist_queue()

    async def clear(self) -> None:
        self._bookmark()
        self.cancel_retry()
        self.queue = []
        self.index = 0
        self.position = 0.0
        self.duration = 0.0
        self.loaded = False
        self.playing = False
        self.wanted_playing = False
        self._shuffle_order = []
        await self._stop_mpv()
        self._persist_queue()

    async def _stop_mpv(self) -> None:
        self._reset_audio_info()
        if self.mpv and self.mpv.is_alive():
            self._ignore_end_until = asyncio.get_running_loop().time() + 1.0
            try:
                await self.mpv.command(["stop"], timeout=3)
            except Exception:
                pass

    async def next(self, *, autoplay: Optional[bool] = None) -> bool:
        if not self.queue:
            return False
        self._bookmark()
        autoplay = self.playing if autoplay is None else autoplay
        if self.shuffle:
            if self._shuffle_pos + 1 < len(self._shuffle_order):
                self._shuffle_pos += 1
                self.index = self._shuffle_order[self._shuffle_pos]
            elif self.repeat == "all":
                self._rebuild_shuffle()
                if len(self._shuffle_order) > 1:
                    self._shuffle_pos = 1
                    self.index = self._shuffle_order[1]
            else:
                return False
        else:
            if self.index + 1 >= len(self.queue):
                if self.repeat == "all":
                    self.index = 0
                else:
                    return False
            else:
                self.index += 1
        return await self._play_index(self.index, autoplay=autoplay, start=0.0)

    async def previous(self, *, autoplay: Optional[bool] = None) -> bool:
        if not self.queue:
            return False
        self._bookmark()
        autoplay = self.playing if autoplay is None else autoplay
        if self.position > 5.0:
            await self.seek(0.0)
            return True
        if self.shuffle and self._shuffle_pos > 0:
            self._shuffle_pos -= 1
            self.index = self._shuffle_order[self._shuffle_pos]
        elif self.index > 0:
            self.index -= 1
        else:
            self.index = len(self.queue) - 1
        return await self._play_index(self.index, autoplay=autoplay, start=0.0)

    async def set_repeat(self, mode: str) -> None:
        await self._drop_prefetch()
        if mode not in ("off", "one", "all"):
            mode = "off"
        self.state.player["repeat"] = mode
        self.state.touch()
        self._notify(force=True)

    async def set_shuffle(self, enabled: bool) -> None:
        await self._drop_prefetch()
        self.state.player["shuffle"] = bool(enabled)
        if enabled:
            self._rebuild_shuffle()
        else:
            self._shuffle_order = []
            self._shuffle_pos = 0
        self.state.touch()
        self._notify(force=True)

    def _rebuild_shuffle(self, explicit: Optional[int] = None) -> None:
        if not self.queue:
            self._shuffle_order = []
            self._shuffle_pos = 0
            return
        current = self.index if explicit is None else max(0, min(len(self.queue) - 1, explicit))
        others = [i for i in range(len(self.queue)) if i != current]
        random.shuffle(others)
        self._shuffle_order = [current] + others
        self._shuffle_pos = 0

    def _advance_index(self, delta: int) -> bool:
        if not self.queue:
            return False
        if self.shuffle:
            if self._shuffle_pos + delta < len(self._shuffle_order) and self._shuffle_pos + delta >= 0:
                self._shuffle_pos += delta
                self.index = self._shuffle_order[self._shuffle_pos]
                return True
            if self.repeat == "all" and delta > 0:
                self._rebuild_shuffle()
                if len(self._shuffle_order) > 1:
                    self._shuffle_pos = 1
                    self.index = self._shuffle_order[1]
                    return True
                self.index = self._shuffle_order[0]
                return True
            return False
        new_index = self.index + delta
        if 0 <= new_index < len(self.queue):
            self.index = new_index
            return True
        if self.repeat == "all" and delta > 0:
            self.index = 0
            return True
        return False

    async def mark_interrupted(self) -> None:
        await self._save(force=True)

    async def resume_at(self) -> bool:
        return await self.play()

    async def levels_changed(self) -> None:
        if self._queued and self._candidate() is not self._queued[0]:
            await self._drop_prefetch()

    async def refresh_replaygain(self) -> None:
        await self._drop_prefetch()
        current = self.current
        if current:
            await self._apply_replaygain(current)
            await self._prefetch()
            self._notify(force=True)

    def get_saved_position(self) -> float:
        return self.position
