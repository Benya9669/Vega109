"""AVRCP Cover Art. Only a client, bound to the selected paired player."""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from pathlib import Path
import tempfile
import time

log = logging.getLogger("vega.bt_art")
OBEX = "org.bluez.obex"
MAX_BYTES = 512 * 1024


def clean_thumbnail(data: bytes) -> bytes:
    from PIL import Image

    if not data or len(data) > MAX_BYTES:
        raise ValueError("Invalid thumbnail size")
    with Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]) as image:
        if max(image.size) > 1024:
            raise ValueError("Invalid thumbnail dimensions")
        image.thumbnail((600, 600))
        out = io.BytesIO()
        image.convert("RGB").save(out, format="JPEG", quality=92)
        return out.getvalue()


class ObexClient:
    """Keep the same D-Bus owner while waiting for the phone's image handle."""
    def __init__(self, directory: Path):
        self.directory = directory
        self.bus = None
        self.session = None

    def open(self, address: str, port: int) -> None:
        import dbus

        self.bus = dbus.SessionBus(private=True)
        options = dbus.Dictionary({"Target": "bip-avrcp", "PSM": dbus.UInt16(port)}, signature="sv")
        self.session = self.bus.call_blocking(
            OBEX, "/org/bluez/obex", OBEX + ".Client1", "CreateSession",
            "sa{sv}", (address, options), timeout=8)

    def close(self) -> None:
        if self.bus is None:
            return
        try:
            if self.session:
                self.bus.call_blocking(OBEX, "/org/bluez/obex", OBEX + ".Client1",
                                       "RemoveSession", "o", (self.session,), timeout=3)
        except Exception as exc:
            log.debug("OBEX session closed: %s", type(exc).__name__)
        finally:
            self.bus.close()
            self.session = self.bus = None

    def thumbnail(self, handle: str) -> bytes:
        # obexd and Vega can have different PrivateTmp namespaces.
        with tempfile.TemporaryDirectory(dir=self.directory, prefix="bt-art-") as folder:
            target = Path(folder) / "cover.jpg"
            path, props = self.bus.call_blocking(
                OBEX, self.session, OBEX + ".Image1", "GetThumbnail", "ss", (str(target), handle), timeout=5)
            deadline = time.monotonic() + 8
            try:
                while props.get("Status") != "complete":
                    if props.get("Status") in ("error", "cancelled") or time.monotonic() > deadline:
                        raise TimeoutError("OBEX transfer failed")
                    if int(props.get("Size", 0)) > MAX_BYTES or int(props.get("Transferred", 0)) > MAX_BYTES:
                        raise ValueError("Thumbnail too large")
                    time.sleep(0.15)
                    try:
                        props = self.bus.call_blocking(
                            OBEX, path, "org.freedesktop.DBus.Properties", "GetAll",
                            "s", (OBEX + ".Transfer1",), timeout=2)
                    except Exception:
                        # BlueZ can unregister a completed transfer before GetAll.
                        if not target.is_file():
                            raise
                        break
                with target.open("rb") as f:
                    return clean_thumbnail(f.read(MAX_BYTES + 1))
            except Exception:
                try:
                    self.bus.call_blocking(OBEX, path, OBEX + ".Transfer1", "Cancel", "", (), timeout=2)
                except Exception:
                    log.debug("OBEX transfer no longer available")
                raise


class CoverArt:
    def __init__(self, client: ObexClient):
        self.client = client
        self.cover_id = ""
        self.data = b""
        self.status = "idle"
        self._session = None
        self._desired = None
        self._task: asyncio.Task | None = None
        self._retry_at = 0.0

    def update(self, peer: tuple[str, int, str] | None, track: dict | None, handle: str) -> None:
        # The handle is scoped to the OBEX session, not a global image id.
        desired = (peer, track, handle) if peer else None
        if self._desired and peer != self._desired[0]:
            self._retry_at = 0.0
        if desired != self._desired:
            self.cover_id, self.data = "", b""
            self._desired = desired
            self.status = "waiting" if peer else "idle"
        if self._task and not self._task.done():
            return
        if self._session == peer and (not peer or not handle or not track or self.data):
            return
        if peer and time.monotonic() < self._retry_at:
            self.status = "unavailable"
            return
        self._task = asyncio.create_task(self._load(peer, desired))

    async def _load(self, peer, desired) -> None:
        try:
            if self._session != peer:
                await asyncio.to_thread(self.client.close)
                self._session = None
                if peer:
                    await asyncio.to_thread(self.client.open, *peer[:2])
                    self._session = peer
            if peer and desired == self._desired and desired[1] and desired[2]:
                data = await asyncio.to_thread(self.client.thumbnail, desired[2])
                if desired == self._desired:
                    self.data = data
                    self.cover_id = "bt-art-" + hashlib.sha256(data).hexdigest()
                    self.status = "ready"
        except Exception as exc:
            log.debug("Cover art unavailable: %s", type(exc).__name__)
            self._retry_at = time.monotonic() + 30
            self._session = None
            if desired == self._desired:
                self.status = "unavailable"
            await asyncio.to_thread(self.client.close)

    async def stop(self) -> None:
        self._desired = None
        if self._task:
            await self._task
        await asyncio.to_thread(self.client.close)
        self.cover_id, self.data, self._session = "", b"", None
