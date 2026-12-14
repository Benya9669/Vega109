from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .state import redact

log = logging.getLogger("vega.mpv")


class MpvError(RuntimeError):
    pass


@dataclass(frozen=True)
class AudioInfo:
    format: str | None = None
    bit_depth: int | None = None
    bitrate: int | None = None
    sample_rate: int | None = None
    decoder: dict | None = None
    output: dict | None = None


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def _pcm(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    fmt, rate = value.get("format"), _positive_int(value.get("samplerate"))
    if (not rate or rate > 1536000 or not isinstance(fmt, str)
            or not re.fullmatch(r"(?:[su](?:8|16|24|32|64)|float|double)p?", fmt)):
        return None
    return {"format":fmt, "rate":rate, "channels":_positive_int(value.get("channel-count"))}


def _kilobits_per_second(value: Any) -> int | None:
    bits = _positive_int(value)
    return max(1, (bits + 500) // 1000) if bits else None


class MpvClient:
    def __init__(
        self,
        socket_path: str | os.PathLike,
        *,
        mpv_bin: str = "mpv",
        pulse_sink: Optional[str] = None,
        replaygain: str = "off",
    ):
        self.socket_path = Path(socket_path)
        self.mpv_bin = mpv_bin
        self.pulse_sink = pulse_sink
        self.replaygain = replaygain
        self.cache_seconds = 60
        self.proc: asyncio.subprocess.Process | None = None
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._request_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._read_task: asyncio.Task | None = None
        self._event_cb: Optional[Callable[[dict], None]] = None
        self._waiters: list[tuple[str, Optional[Callable[[dict], bool]], asyncio.Future]] = []
        self._connected = asyncio.Event()

    def set_event_callback(self, cb: Callable[[dict], None]) -> None:
        self._event_cb = cb

    async def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        env = os.environ.copy()
        if self.pulse_sink:
            env["PULSE_SINK"] = self.pulse_sink
        args = [
            self.mpv_bin,
            "--no-video",
            "--no-terminal",
            "--really-quiet",
            "--idle=yes",
            "--ao=pulse",
            "--audio-channels=stereo",
            "--volume=100",
            "--volume-max=200",
            "--replaygain=no",
            "--gapless-audio=yes",
            "--prefetch-playlist=yes",
            "--cache=yes",
            "--cache-secs=60",
            "--demuxer-max-bytes=64MiB",
            "--demuxer-max-back-bytes=8MiB",
            "--network-timeout=20",
            "--resume-playback=no",
            "--save-position-on-quit=no",
            f"--input-ipc-server={self.socket_path}",
        ]
        self.proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        deadline = asyncio.get_running_loop().time() + 12
        while asyncio.get_running_loop().time() < deadline:
            if self.proc.returncode is not None:
                raise MpvError(f"mpv завершился с кодом {self.proc.returncode}")
            try:
                self.reader, self.writer = await asyncio.open_unix_connection(str(self.socket_path))
                break
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                await asyncio.sleep(0.1)
        else:
            raise MpvError("Не удалось подключиться к IPC mpv")
        self._connected.set()
        self._read_task = asyncio.create_task(self._reader_loop(), name="mpv-reader")
        await self.command(["observe_property", 1, "time-pos"])
        await self.command(["observe_property", 2, "duration"])
        await self.command(["observe_property", 3, "pause"])
        await self.command(["observe_property", 4, "idle-active"])
        await self.command(["observe_property", 5, "paused-for-cache"])

    async def _reader_loop(self) -> None:
        assert self.reader is not None
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                try:
                    message = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if "request_id" in message:
                    future = self._pending.pop(int(message["request_id"]), None)
                    if future and not future.done():
                        if message.get("error") not in (None, "success"):
                            future.set_exception(MpvError(str(message.get("error"))))
                        else:
                            future.set_result(message.get("data"))
                elif message.get("event"):
                    self._dispatch_event(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("mpv reader stopped: %s", redact(exc))
        finally:
            self._connected.clear()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(MpvError("Соединение с mpv потеряно"))
            self._pending.clear()
            for _, _, future in self._waiters:
                if not future.done():
                    future.set_exception(MpvError("Соединение с mpv потеряно"))
            self._waiters.clear()

    def _dispatch_event(self, event: dict) -> None:
        name = str(event.get("event", ""))
        if name.startswith("property-change") and event.get("name") == "pause":
            pass
        remaining = []
        for wanted, predicate, future in self._waiters:
            if future.done():
                continue
            if wanted == name and (predicate is None or predicate(event)):
                future.set_result(event)
            else:
                remaining.append((wanted, predicate, future))
        self._waiters = remaining
        if self._event_cb:
            try:
                self._event_cb(event)
            except Exception as exc:
                log.warning("mpv event callback failed: %s", redact(exc))

    async def wait_for_event(
        self,
        name: str,
        predicate: Optional[Callable[[dict], bool]] = None,
        timeout: float = 10.0,
    ) -> dict:
        future = asyncio.get_running_loop().create_future()
        self._waiters.append((name, predicate, future))
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._waiters = [w for w in self._waiters if w[2] is not future]

    async def command(self, command: list[Any], timeout: float = 10.0) -> Any:
        if not self._connected.is_set() or self.writer is None:
            raise MpvError("mpv не подключён")
        self._request_id += 1
        request_id = self._request_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        payload = json.dumps({"command": command, "request_id": request_id}, ensure_ascii=False)
        self.writer.write(payload.encode("utf-8") + b"\n")
        await self.writer.drain()
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(request_id, None)
            raise MpvError(f"mpv не ответил на команду {command[0]}") from exc

    async def get_property(self, name: str, timeout: float = 4.0) -> Any:
        return await self.command(["get_property", name], timeout=timeout)

    async def set_property(self, name: str, value: Any, timeout: float = 4.0) -> None:
        await self.command(["set_property", name, value], timeout=timeout)

    async def _optional_audio_property(self, name: str) -> Any:
        try:
            return await self.get_property(name, timeout=0.5)
        except (MpvError, OSError):
            return None

    async def get_audio_bitrate(self) -> int | None:
        return _kilobits_per_second(await self._optional_audio_property("audio-bitrate"))

    async def get_audio_info(self) -> AudioInfo:
        selected, decoded, sent = await asyncio.gather(
            self._optional_audio_property("current-tracks/audio"),
            self._optional_audio_property("audio-params"),
            self._optional_audio_property("audio-out-params"),
        )
        decoder = _pcm(decoded)
        track = selected if isinstance(selected, dict) else {}
        raw_codec = track.get("codec")
        codec = raw_codec.strip().lower() if isinstance(raw_codec, str) else ""
        pcm = re.fullmatch(r"pcm_[suf](8|16|24|32|64)(?:le|be)?(?:_planar)?", codec)
        sample_rate = _positive_int(track.get("demux-samplerate"))
        bitrate = _kilobits_per_second(track.get("demux-bitrate"))
        if sample_rate is None:
            sample_rate = (decoder["rate"] if decoder else
                           _positive_int(await self._optional_audio_property("audio-params/samplerate")))
        if bitrate is None:
            bitrate = await self.get_audio_bitrate()
        # The decoder's PCM buffer width can exceed the source bit depth.
        return AudioInfo(
            format="PCM" if codec.startswith("pcm_") else codec.upper() or None,
            bit_depth=int(pcm[1]) if pcm else None,
            bitrate=bitrate,
            sample_rate=sample_rate,
            decoder=decoder, output=_pcm(sent),
        )

    async def load(self, url: str, start: float = 0.0, pause: bool = False, *,
                   podcast_mp3: bool = False) -> None:
        # Keep mpv paused while the network stream is opened so a new track
        # never leaks a fraction of audio before its position is restored.
        try:
            await self.set_property("pause", True)
        except MpvError:
            pass
        loaded = asyncio.create_task(
            self.wait_for_event("file-loaded", timeout=20.0), name="mpv-file-loaded"
        )
        failed = asyncio.create_task(
            self.wait_for_event(
                "end-file",
                lambda event: str(event.get("reason", "")) == "error",
                timeout=20.0,
            ),
            name="mpv-load-failed",
        )
        try:
            command = ["loadfile", url, "replace"]
            if podcast_mp3:
                # File-local on mpv >= 0.38. Avoid downloading an entire long
                # episode up to the bookmark before audio can resume.
                command.extend([-1, {"demuxer-lavf-o": "fflags=+fastseek"}])
            await self.command(command)
            done, pending = await asyncio.wait(
                {loaded, failed}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if loaded in done:
                try:
                    loaded.result()
                except MpvError:
                    raise
            else:
                failed.result()
                raise MpvError("Не удалось открыть поток")
        except Exception:
            loaded.cancel()
            failed.cancel()
            await asyncio.gather(loaded, failed, return_exceptions=True)
            raise
        if start > 0.2:
            try:
                await self.command(["seek", start, "absolute+exact"], timeout=6)
            except MpvError:
                pass
        await self.set_property("pause", pause)

    async def stop(self) -> None:
        if self.writer is not None:
            try:
                await self.command(["quit"], timeout=2)
            except Exception:
                pass
        if self.proc and self.proc.returncode is None:
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        if self._read_task:
            self._read_task.cancel()
            try:
                await self._read_task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            self.socket_path.unlink()
        except OSError:
            pass

    def is_alive(self) -> bool:
        return bool(self.proc and self.proc.returncode is None and self._connected.is_set())
