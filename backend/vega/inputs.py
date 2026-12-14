"""One manually selected LAN receiver or public internet radio, owned by Vega."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import secrets
import shutil
import socket
from pathlib import Path

import aiohttp
from yarl import URL

log = logging.getLogger("vega.inputs")
BINARIES = {"radio": "ffmpeg", "airplay": "shairport-sync", "dlna": "gmediarender",
            "spotify": "librespot"}
LABELS = {"airplay": "AirPlay", "dlna": "DLNA", "spotify": "Spotify Connect"}
TYPES = {"audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/aac": "aac",
         "audio/aacp": "aac", "audio/ogg": "ogg", "application/ogg": "ogg"}


def station(name: str, url: str) -> dict:
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
        raise ValueError("Введите название станции")
    return {"id": secrets.token_hex(8), "name": name.strip(), "url": public_url(url)}


def public_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 2048 or not url.isprintable():
        raise ValueError("Проверьте адрес станции")
    parsed = URL(url.strip())
    host = parsed.raw_host or ""
    if (parsed.scheme not in ("http", "https") or parsed.user is not None
            or parsed.password is not None or parsed.fragment or parsed.port not in (80, 443, 8000, 8080, 8443)
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host)
            or host.endswith((".local", ".localhost", ".internal"))):
        raise ValueError("Нужен адрес публичного аудиопотока")
    return str(parsed)


class PublicResolver(aiohttp.resolver.ThreadedResolver):
    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list:
        records = await super().resolve(host, port, family)
        for record in records:
            address = ipaddress.ip_address(record["host"])
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise OSError("Нужен публичный адрес радиостанции")
        return records


class Inputs:
    def __init__(self, cache: Path):
        self.cache = cache
        self.available = {key: bool(shutil.which(exe)) for key, exe in BINARIES.items()}
        self.kind = ""
        self.label = ""
        self.station_id = ""
        self.error = ""
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None

    @property
    def finished(self) -> bool:
        return bool(self._task and self._task.done())

    def snapshot(self, stations: list) -> dict:
        return {"active": self.kind, "label": self.label, "station_id": self.station_id,
                "available": self.available, "error": self.error,
                "stations": [{"id": s["id"], "name": s["name"]} for s in stations]}

    async def _spawn(self, args: list[str], sink: str, pipe: bool = False) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            *args, env={**os.environ, "PULSE_SINK": sink},
            stdin=asyncio.subprocess.PIPE if pipe else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)

    async def _terminate(self) -> None:
        proc = self._proc
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                await proc.wait()
        self._proc = None

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self._terminate()
        self.kind = self.label = self.station_id = ""

    async def start(self, kind: str, sink: str, item: dict | None = None) -> None:
        if not self.available.get(kind) or (kind == "radio" and not item):
            raise ValueError("Вход недоступен")
        await self.stop()
        self.error = ""
        if item and kind == "radio":
            self.station_id, self.label = item["id"], item["name"]
            self._task = asyncio.create_task(self._radio(item["url"], sink))
        else:
            if kind == "airplay":
                # Never inherit a system daemon's ALSA output or hook commands.
                path = self.cache / "airplay.conf"
                path.write_text('general = { name = "Vega"; output_backend = "pa"; };\n',
                                encoding="utf-8")
                args = ["shairport-sync", "-c", str(path.resolve()), "-o", "pa"]
            elif kind == "dlna":
                args = ["gmediarender", "-f", "Vega", "--mime-filter", "audio",
                        "--gstout-audiosink", "pulsesink", "--gstout-audiodevice", sink]
            else:
                args = ["librespot", "--name", "Vega", "--backend", "pulseaudio"]
            await self._spawn(args, sink)
            self.label = LABELS[kind]
            self._task = asyncio.create_task(self._proc.wait())
        self.kind = kind

    async def _radio(self, url: str, sink: str) -> None:
        timeout = aiohttp.ClientTimeout(total=None, connect=8, sock_read=15)
        connector = aiohttp.TCPConnector(resolver=PublicResolver(), ttl_dns_cache=30)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector,
                                         auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar()) as client:
            for delay in (0, 2, 5, 15):
                await asyncio.sleep(delay)
                try:
                    location = URL(url)
                    for _ in range(5):
                        async with client.get(location, allow_redirects=False) as response:
                            if response.status in (301, 302, 303, 307, 308):
                                target = location.join(URL(response.headers.get("Location", "")))
                                if location.scheme == "https" and target.scheme != "https":
                                    raise ValueError("HTTPS required")
                                location = URL(station("Radio", str(target))["url"])
                                continue
                            codec = TYPES.get(response.content_type)
                            if response.status != 200 or not codec:
                                raise ValueError("Invalid radio response")
                            await self._spawn(["ffmpeg", "-nostdin", "-loglevel", "error",
                                "-protocol_whitelist", "pipe", "-f", codec, "-i", "pipe:0",
                                "-vn", "-ac", "2", "-f", "pulse", "-device", sink, "Vega Radio"],
                                sink, pipe=True)
                            stream = self._proc.stdin
                            async for chunk in response.content.iter_chunked(16384):
                                stream.write(chunk)
                                await asyncio.wait_for(stream.drain(), 10)
                            break
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ValueError) as exc:
                    log.warning("Radio stream interrupted: %s", type(exc).__name__)
                finally:
                    await self._terminate()
        self.error = "Эфир недоступен. Проверьте прямой адрес MP3, AAC или Ogg и поддержку Pulse в FFmpeg."
