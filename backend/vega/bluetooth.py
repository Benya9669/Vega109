from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Optional

from .state import redact
from .bt_art import CoverArt

log = logging.getLogger("vega.bluetooth")

try:
    import dbus  # type: ignore
except Exception:  # pragma: no cover - optional at import time
    dbus = None  # type: ignore


def _s(value: Any) -> str:
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:
        return ""


def _milliseconds(value: Any) -> int | None:
    # AVRCP uses UINT32_MAX as a sentinel. Missing and zero are different.
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 0xFFFFFFFF:
        return int(value)
    return None


def parse_managed_objects(objects: dict) -> dict:
    """Parse BlueZ GetManagedObjects into a stable, JSON-friendly shape."""
    adapters: list[dict] = []
    devices: list[dict] = []
    players: dict[str, dict] = {}
    transports: dict[str, dict] = {}
    art = {}

    for path, interfaces in (objects or {}).items():
        if not isinstance(interfaces, dict):
            continue
        adapter = interfaces.get("org.bluez.Adapter1")
        if isinstance(adapter, dict):
            adapters.append(
                {
                    "path": _s(path),
                    "address": _s(adapter.get("Address")),
                    "name": _s(adapter.get("Name")),
                    "alias": _s(adapter.get("Alias")),
                    "powered": bool(adapter.get("Powered", False)),
                    "discoverable": bool(adapter.get("Discoverable", False)),
                    "pairable": bool(adapter.get("Pairable", False)),
                }
            )
        device = interfaces.get("org.bluez.Device1")
        if isinstance(device, dict):
            address = _s(device.get("Address"))
            item = {
                "path": _s(path),
                "address": address,
                "name": _s(device.get("Alias") or device.get("Name") or address),
                "paired": bool(device.get("Paired", False)),
                "rssi": int(device["RSSI"]) if isinstance(device.get("RSSI"), int) else None,
                "trusted": bool(device.get("Trusted", False)),
                "connected": bool(device.get("Connected", False)),
                "icon": _s(device.get("Icon")),
                "adapter": _s(device.get("Adapter")),
                "battery": None,
            }
            battery = interfaces.get("org.bluez.Battery1")
            if isinstance(battery, dict):
                try:
                    item["battery"] = int(battery.get("Percentage"))
                except (TypeError, ValueError):
                    item["battery"] = None
            devices.append(item)
        media = interfaces.get("org.bluez.MediaPlayer1")
        if isinstance(media, dict):
            track = media.get("Track") if isinstance(media.get("Track"), dict) else {}
            art[_s(path)] = (_s(media.get("Device") or (_s(path) if device else _s(path).rsplit("/", 1)[0])),
                             media.get("ObexPort"), _s(track.get("ImgHandle")))
            players[_s(path)] = {
                "status": _s(media.get("Status")),
                "position": _milliseconds(media.get("Position")),
                "track": {
                    "title": _s(track.get("Title")),
                    "artist": _s(track.get("Artist")),
                    "album": _s(track.get("Album")),
                    "duration": (_milliseconds(track.get("Duration")) or 0) / 1000,
                    "number": _s(track.get("TrackNumber")),
                }
                if track
                else None,
            }
        transport = interfaces.get("org.bluez.MediaTransport1")
        if isinstance(transport, dict):
            transports[_s(path)] = {
                "state": _s(transport.get("State")),
                "device": _s(transport.get("Device")),
                "codec": _s(transport.get("Codec")),
                "volume": int(transport.get("Volume") or 0) if transport.get("Volume") is not None else None,
            }

    devices.sort(key=lambda d: (not d["connected"], not d["paired"], d["name"].casefold()))
    active_transport = next((t for t in transports.values() if t["state"] == "active"), None)
    active_device = (active_transport or {}).get("device")
    candidates = (path for path in players if not active_device or art[path][0] == active_device)
    media_path = min(candidates, key=lambda p: {"playing": 0, "paused": 1}.get(players[p]["status"], 2),
                     default="")
    player = players.get(media_path)
    device_path, port, handle = art.get(media_path, ("", None, ""))
    peer = next((d for d in devices if d["path"] == device_path and d["connected"] and d["paired"]), None)
    endpoint = None
    if (peer and isinstance(port, int) and 0 < port <= 65535
            and re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", peer["address"])):
        endpoint = (peer["address"], int(port), media_path)

    return {
        "adapters": adapters,
        "devices": devices,
        "players": players,
        "transports": transports,
        "media_path": media_path,
        "player": player,
        "art_peer": endpoint,
        "art_handle": handle if re.fullmatch(r"[0-9]{7}", handle) else "",
        "transport_active": active_transport is not None,
    }


class BluetoothService:
    def __init__(self, state, runner=None, artwork: CoverArt | None = None):
        self.state = state
        self.artwork = artwork
        self.devices: list[dict] = []
        self.adapters: list[dict] = []
        self.player: Optional[dict] = None
        self._position_at: float | None = None
        self.media_path = ""
        self.transport_active = False
        self.pairing_until = 0.0
        self.last_error: Optional[str] = None
        self._poll_task: asyncio.Task | None = None
        self._pair_task: asyncio.Task | None = None
        self._trusted_seen: set[str] = set()
        self._runner = runner

    async def _run(self, args: list[str], timeout: float = 12.0) -> tuple[int, str, str]:
        if self._runner is not None:
            return await self._runner.run(args, timeout=timeout)
        from .audio import CommandRunner

        return await CommandRunner().run(args, timeout=timeout)

    async def start(self) -> None:
        # A slow BlueZ adapter must not block HTTP readiness on boot or OTA.
        self._poll_task = asyncio.create_task(self._poll_loop(), name="bluetooth-poll")

    async def stop(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except (asyncio.CancelledError, Exception):
                pass
        if self._pair_task:
            self._pair_task.cancel()
            try:
                await self._pair_task
            except (asyncio.CancelledError, Exception):
                pass
        if self.artwork:
            await self.artwork.stop()

    async def _poll_loop(self) -> None:
        while True:
            await self.refresh()
            if self.pairing_until and time.time() > self.pairing_until:
                await self.end_pairing()
            await asyncio.sleep(2.0)

    @staticmethod
    def _query_managed() -> dict:
        if dbus is None:
            return {}
        bus = dbus.SystemBus()
        manager = bus.get_object("org.bluez", "/")
        return manager.GetManagedObjects(dbus_interface="org.freedesktop.DBus.ObjectManager",timeout=4)

    async def refresh(self) -> None:
        try:
            if dbus is not None:
                objects = await asyncio.to_thread(self._query_managed)
                parsed = parse_managed_objects(objects)
                self.adapters = parsed["adapters"]
                self.devices = [
                    d for d in parsed["devices"]
                    if d.get("paired") or d.get("trusted") or d.get("connected")
                ]
                self._update_player(parsed["media_path"], parsed["player"])
                if self.artwork:
                    self.artwork.update(parsed["art_peer"], (self.player or {}).get("track"), parsed["art_handle"])
                self.transport_active = bool(parsed["transport_active"])
            else:
                await self._refresh_bluetoothctl()
            await self._trust_new_devices()
        except Exception as exc:
            self.last_error = redact(exc)
            log.debug("Bluetooth D-Bus refresh failed: %s", self.last_error)
            try:
                await self._refresh_bluetoothctl()
            except Exception as fallback_exc:
                log.debug("Bluetooth fallback failed: %s", redact(fallback_exc))

    async def _refresh_bluetoothctl(self) -> None:
        code, out, _ = await self._run(["bluetoothctl", "devices"], timeout=8)
        devices: list[dict] = []
        if code == 0:
            for line in out.splitlines():
                parts = line.split(" ", 2)
                if len(parts) < 3 or parts[0] != "Device":
                    continue
                address, name = parts[1], parts[2]
                info_code, info, _ = await self._run(["bluetoothctl", "info", address], timeout=6)
                devices.append(
                    {
                        "address": address,
                        "name": name,
                        "paired": "Paired: yes" in info if info_code == 0 else True,
                        "trusted": "Trusted: yes" in info if info_code == 0 else False,
                        "connected": "Connected: yes" in info if info_code == 0 else False,
                        "battery": None,
                        "icon": "",
                    }
                )
        self.devices = [d for d in devices if d["paired"] or d["connected"]]
        self.devices.sort(key=lambda d: (not d["connected"], d["name"].casefold()))
        self._update_player("", None)
        if self.artwork:
            self.artwork.update(None, None, "")
        self.transport_active = False

    def _update_player(self, path: str, player: dict | None) -> None:
        # Some phones repeat the last reported position between AVRCP events.
        if path != self.media_path or player != self.player:
            self._position_at = time.monotonic() if player else None
        self.media_path = path
        self.player = player

    def _position_ms(self) -> int | None:
        player = self.player or {}
        position = player.get("position")
        if position is None:
            return None
        if self.media_playing and self._position_at is not None:
            position += max(0, int((time.monotonic() - self._position_at) * 1000))
        duration = (player.get("track") or {}).get("duration") or 0
        return min(position, round(duration * 1000)) if duration else position

    async def _trust_new_devices(self) -> None:
        for device in self.devices:
            address = device["address"]
            if device.get("paired") and not device.get("trusted") and address not in self._trusted_seen:
                self._trusted_seen.add(address)
                code, _, err = await self._run(["bluetoothctl", "trust", address], timeout=8)
                if code != 0:
                    self.last_error = redact(err.strip()) or "Не удалось пометить телефон доверенным"
                    continue
                trusted = set(self.state.state.setdefault("bluetooth", {}).get("trusted", []))
                trusted.add(address)
                self.state.state["bluetooth"]["trusted"] = sorted(trusted)
                self.state.touch()

    @property
    def connected(self) -> bool:
        return any(d.get("connected") for d in self.devices)

    @property
    def connected_device(self) -> Optional[dict]:
        return next((d for d in self.devices if d.get("connected")), None)

    @property
    def media_playing(self) -> bool:
        return bool(self.player and self.player.get("status") == "playing")

    @property
    def streaming(self) -> bool:
        return bool(self.media_playing or self.transport_active)

    @property
    def avrcp_available(self) -> bool:
        return bool(self.media_path)

    def snapshot(self) -> dict:
        track = self.player.get("track") if self.player else None
        if track and self.artwork and self.artwork.cover_id:
            track = {**track, "cover_art": self.artwork.cover_id}
        return {
            "name": self.state.settings.get("bt_name", "VEGA-109 BT"),
            "connected": self.connected,
            "streaming": self.streaming,
            "transport_active": self.transport_active,
            "pairing_until": self.pairing_until,
            "pairable": any(a.get("pairable") for a in self.adapters),
            "discoverable": any(a.get("discoverable") for a in self.adapters),
            "devices": self.devices,
            "connected_device": self.connected_device,
            "avrcp": {
                "available": self.avrcp_available,
                "status": (self.player or {}).get("status", ""),
                "position": self._position_ms(),
                "artwork": self.artwork.status if self.artwork else "idle",
                "track": track,
            },
            "error": self.last_error,
        }

    async def start_pairing(self, seconds: int = 120) -> dict:
        seconds = max(30, min(300, int(seconds)))
        commands = [
            ["bluetoothctl", "power", "on"],
            ["bluetoothctl", "pairable", "on"],
            ["bluetoothctl", "discoverable", "on"],
        ]
        for cmd in commands:
            code, _, err = await self._run(cmd, timeout=10)
            if code != 0:
                self.last_error = redact(err.strip()) or f"Не удалось выполнить {cmd[1]}"
        name = str(self.state.settings.get("bt_name", "VEGA-109 BT"))
        await self._run(["bluetoothctl", "system-alias", name], timeout=10)
        self.pairing_until = time.time() + seconds
        if self._pair_task:
            self._pair_task.cancel()
        self._pair_task = asyncio.create_task(self._end_pairing_later(seconds), name="bt-pair-window")
        return self.snapshot()

    async def _end_pairing_later(self, seconds: int) -> None:
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            return
        await self.end_pairing()

    async def end_pairing(self) -> None:
        self.pairing_until = 0.0
        await self._run(["bluetoothctl", "discoverable", "off"], timeout=8)
        await self._run(["bluetoothctl", "pairable", "off"], timeout=8)

    async def disconnect(self, address: str) -> bool:
        code, _, err = await self._run(["bluetoothctl", "disconnect", address], timeout=12)
        if code != 0:
            self.last_error = redact(err.strip())
            return False
        await self.refresh()
        return True

    async def forget(self, address: str) -> bool:
        code, _, err = await self._run(["bluetoothctl", "remove", address], timeout=12)
        if code != 0:
            self.last_error = redact(err.strip())
            return False
        trusted = set(self.state.state.setdefault("bluetooth", {}).get("trusted", []))
        trusted.discard(address)
        self.state.state["bluetooth"]["trusted"] = sorted(trusted)
        self.state.touch()
        await self.refresh()
        return True

    async def connect(self, address: str) -> bool:
        code, _, err = await self._run(["bluetoothctl", "connect", address], timeout=20)
        if code != 0:
            self.last_error = redact(err.strip())
            return False
        await self.refresh()
        return True

    async def avrcp(self, action: str) -> bool:
        if not self.media_path or dbus is None:
            return False
        methods = {
            "play": "Play",
            "pause": "Pause",
            "next": "Next",
            "previous": "Previous",
        }
        method = methods.get(action)
        if not method:
            return False

        def call() -> None:
            bus = dbus.SystemBus()
            obj = bus.get_object("org.bluez", self.media_path)
            getattr(dbus.Interface(obj, "org.bluez.MediaPlayer1"), method)()

        try:
            await asyncio.to_thread(call)
            await asyncio.sleep(0.3)
            await self.refresh()
            return True
        except Exception as exc:
            self.last_error = redact(exc)
            return False
