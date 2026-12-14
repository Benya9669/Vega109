"""Temporary output gain for source and format changes under Vega's control lock."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Callable

from .model import UsbDac

if TYPE_CHECKING:
    from .audio import PipeWireAudio

log = logging.getLogger("vega.fade")
RAMP_MS = 64
# Allow two 1024-frame graph cycles at 44.1 kHz before fixing the endpoint.
SETTLE = RAMP_MS / 1000 + .050


class OutputFade:
    """SPA volume multiplies, but never replaces, channelVolumes and mute."""

    def __init__(self, audio: PipeWireAudio):
        self.audio = audio
        self.busy = False
        self.pending: dict[tuple[str, str], float] = {}
        self.last_error = ""
        self.count = 0
        self.retry_at = 0.0

    @property
    def retry_due(self) -> bool:
        return bool(self.pending) and not self.busy and time.monotonic() >= self.retry_at

    def _present(self, key: tuple[str, str]) -> bool:
        return any((d.uid, d.node_name) == key for d in self.audio.devices)

    async def _read(self, name: str) -> float | None:
        # Never pass a pattern, numeric global or special selector to pw-cli.
        if not re.fullmatch(r"[a-zA-Z_][\w.-]*", name, re.ASCII) or name == "all":
            return None
        code, out, _ = await self.audio.runner.run(
            ["pw-cli", "enum-params", name, "Props"], timeout=1.5)
        values = re.findall(r":Props:volume\b[^\n]*\n\s*Float\s+([0-9.]+)", out)
        if code or len(values) != 1:
            return None
        try:
            value = float(values[0])
        except ValueError:
            return None
        return value if 0 < value <= 1 else None

    async def _write(self, name: str, value: float, ramp: bool) -> bool:
        params = {"volume": value}
        if ramp:
            params.update(volumeRampTime=RAMP_MS, volumeRampStepSamples=24)
        code, out, err = await self.audio.runner.run(
            ["pw-cli", "set-param", name, "Props", json.dumps(params)], timeout=1.5)
        # pw-cli can report an unknown target on stderr with exit status zero.
        return code == 0 and "Error:" not in err and ":Props:volume " in out

    async def _gain(self, key: tuple[str, str], value: float, ramp: bool) -> bool:
        if ramp and self._present(key):
            try:
                if await self._write(key[1], value, True):
                    await asyncio.sleep(SETTLE)
            except asyncio.CancelledError:
                # A submitted SPA sequence can outlive the pw-cli process.
                await asyncio.sleep(SETTLE)
                raise
        # Some PipeWire versions leave the last interpolated sample below
        # the requested gain. Pin exact silence / original gain explicitly.
        return self._present(key) and await self._write(key[1], value, False)

    async def hold(self, dac: UsbDac, ramp: bool = False) -> None:
        """Also silence a replacement ALSA node before moving streams to it."""
        key = dac.uid, dac.node_name
        if not self.busy or not self._present(key):
            return
        if key not in self.pending:
            initial = await self._read(dac.node_name)
            if initial is None:
                self.last_error = "Узел не подтвердил исходный уровень PipeWire"
                log.warning("%s", self.last_error)
                return
            self.pending[key] = initial
        if not await self._gain(key, 0., ramp):
            self.last_error = "Не удалось подтвердить приглушение выхода"
            log.warning("%s", self.last_error)

    async def restore(self, audible: bool = False) -> None:
        active = self.audio.active
        for key, initial in list(self.pending.items()):
            # A removed node must not be addressed by its old, reusable id.
            if not self._present(key):
                if self.audio._graph_payload is not None:
                    del self.pending[key]
                continue
            ramp = bool(audible and active and key == (active.uid, active.node_name)
                        and self.audio.route_ready and not self.audio.state.settings["muted"])
            if await self._gain(key, initial, ramp) or await self._gain(key, initial, False):
                del self.pending[key]
        if self.pending:
            self.retry_at = time.monotonic() + 5.0
            self.last_error = "Не удалось восстановить уровень выхода PipeWire"
            log.warning("%s", self.last_error)
        elif self.retry_at:
            self.retry_at = 0.0
            self.last_error = ""

    @asynccontextmanager
    async def switch(self, enabled: bool, audible: Callable[[], object]):
        """Nested source arbitration during a route rebuild shares one fade."""
        if not enabled or self.busy or self.audio.state.settings["muted"]:
            yield
            return
        self.busy = True
        self.last_error = ""
        try:
            active = self.audio.active
            if active and self.audio.route_ready:
                await self.hold(active, ramp=bool(audible()))
            yield
        finally:
            try:
                if self.pending:
                    self.count += 1
                    # Keep the control lock until restore completes, including cancellation.
                    task = asyncio.create_task(self.restore(bool(audible())))
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        await task
                        raise
            finally:
                self.busy = False
