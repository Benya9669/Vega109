"""Vega's per-user WirePlumber A2DP sink codec policy."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import tempfile

CODECS = ("ldac", "aptx_hd", "aptx", "aac", "sbc_xq", "sbc")


def configuration(codec: str) -> bytes:
    if codec not in ("auto", *CODECS):
        raise ValueError("Неизвестный кодек")
    allowed = CODECS if codec == "auto" else (codec,) if codec == "sbc" else (codec, "sbc")
    return (f"# Vega codec: {codec}\nmonitor.bluez.properties = {{\n"
            f"  override.bluez5.codecs = [ {' '.join(allowed)} ]\n}}\n").encode()


def has_decoder(path: Path, plugin: str) -> bool:
    if not path.is_file():
        return False
    if plugin != "ldac":
        return True
    # Debian also ships an encoder-only LDAC SPA module. The receiver
    # plugin built by vega-ldac exports both decoder symbols.
    try:
        with path.open("rb") as binary:
            data = binary.read(8 * 1024 * 1024)
        return b"ldacBT_init_handle_decode" in data and b"ldacBT_decode" in data
    except OSError:
        return False


def installed() -> list[str]:
    roots = list(Path("/usr/lib").glob("*/spa-0.2/bluez5"))
    roots.append(Path("/usr/lib/spa-0.2/bluez5"))
    if not {"bluetooth", "ldac"}.intersection(os.environ.get("VEGA_DISABLED", "").split(",")):
        roots.append(Path("/opt/vega/ldac/active/spa-0.2/bluez5"))
    result = []
    for codec in CODECS:
        plugin = {"aptx_hd": "aptx", "sbc_xq": "sbc"}.get(codec, codec)
        if codec == "sbc" or any(has_decoder(root / f"libspa-codec-bluez5-{plugin}.so", plugin) for root in roots):
            result.append(codec)
    return result


class CodecPolicy:
    def __init__(self, home: Path, runner):
        self.path = home / ".config/wireplumber/wireplumber.conf.d/zz-vega-codec.conf"
        self.runner = runner
        self.options = installed()
        self.lock = asyncio.Lock()
        self.selected = "auto"
        if self.path.is_file():
            data = self.path.read_bytes()
            self.selected = next((c for c in CODECS if configuration(c) == data), "auto")

    def _write(self, data: bytes) -> None:
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as temp:
            temp.write(data)
        try:
            os.replace(temp.name, self.path)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    async def _restart(self) -> bool:
        for command in (["restart"], ["is-active", "--quiet"]):
            code, _, _ = await self.runner.run(
                ["systemctl", "--user", *command, "wireplumber.service"], timeout=15)
            if code:
                return False
            if command[0] == "restart":
                await asyncio.sleep(0.7)
        return True

    async def apply(self, codec: str) -> None:
        if codec != "auto" and codec not in self.options:
            raise ValueError("Модуль этого кодека не найден на плате")
        async with self.lock:
            if codec == self.selected:
                return
            previous = self.path.read_bytes() if self.path.exists() else None
            if codec == "auto":
                self.path.unlink(missing_ok=True)
            else:
                self._write(configuration(codec))
            try:
                if not await self._restart():
                    raise RuntimeError("WirePlumber не запустился. Возвращена прежняя настройка.")
            except (Exception, asyncio.CancelledError):
                if previous is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self._write(previous)
                if not await self._restart():
                    raise RuntimeError("Не удалось восстановить WirePlumber. Проверьте vega-status.")
                raise
            self.selected = codec
