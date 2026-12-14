"""Optional SSD1306 status panel. No browser, audio capture or polling required."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import time

log = logging.getLogger("vega.oled")
IDLE = 120
RETRY = 30


@dataclass(frozen=True)
class Screen:
    source: str
    title: str
    artist: str
    quality: str
    level: str
    playing: bool
    progress: int = -1


def describe(s: dict) -> Screen:
    p, bt, m, vol = (s[k] for k in ("player", "bluetooth", "music", "volume"))
    source = s["source"]["active"]
    level = "MUTE" if vol["muted"] else f'{vol["percent"]}%'
    if not s["output"]["active"]:
        return Screen("VEGA", "Подключите", "USB-ЦАП", "SU-109", level, False)
    if m.get("active"):
        label = {"airplay":"AirPlay", "dlna":"DLNA", "spotify":"Spotify", "radio":"Радио"}.get(m["active"], "Эфир")
        return Screen(label, m.get("label") or label, "", "LIVE", level, True)
    if source == "bluetooth":
        av = bt.get("avrcp") or {}
        track = av.get("track") or {}
        label = "Bluetooth"
        position = av.get("position")
        position = position / 1000 if position is not None else None
        duration = track.get("duration")
        playing = bt.get("streaming", False)
        codec = bt.get("codec") or ""
        quality = {"aptx_hd":"aptX HD", "aptx":"aptX", "sbc_xq":"SBC XQ"}.get(codec, codec.upper())
        fallback = (bt.get("connected_device") or {}).get("name") or "Bluetooth"
    else:
        track = p.get("track") or {}
        label = {"smb":"SMB", "usb":"USB", "podcast":"Подкасты", "webdav":"WebDAV"}.get(track.get("source"), "Nextcloud" if track else "VEGA")
        playing, position, duration = p["playing"], p.get("position"), p.get("duration")
        audio = p.get("audio_info") or {}
        quality = audio.get("format") or ""
        if audio.get("sample_rate"):
            quality += f' {audio["sample_rate"]/1000:g} кГц'
        fallback = "Готов к работе"
    progress = round(max(0, min(1, position / duration)) * 124) if position is not None and duration and duration > 0 else -1
    return Screen(label, track.get("title") or fallback, track.get("artist") or "",
                  quality if playing else "Пауза" if track else "SU-109", level, playing, progress)


class Renderer:
    def __init__(self, fonts: Path):
        from PIL import ImageFont
        self.small = ImageFont.truetype(str(fonts / "arimo-400.ttf"), 11)
        self.bold = ImageFont.truetype(str(fonts / "arimo-700.ttf"), 14)

    def image(self, frame: Screen, phase: int):
        from PIL import Image, ImageDraw
        image = Image.new("1", (128,64))
        draw = ImageDraw.Draw(image)
        # Shift the static labels by one pixel to distribute OLED wear.
        x, y = 1 + phase % 2, (phase // 2) % 2

        def line(top, text, font, width=124):
            text = " ".join(text[:100].split())
            if draw.textlength(text, font=font) > width:
                while text and draw.textlength(text + "…", font=font) > width:
                    text = text[:-1]
                text += "…"
            draw.text((x,top+y),text,font=font,fill=1,anchor="lt")

        line(1,frame.source,self.small,86)
        draw.text((125+x,1+y),frame.level,font=self.small,fill=1,anchor="rt")
        draw.line((x,13+y,x+123,13+y),1)
        line(17,frame.title,self.bold)
        line(34,frame.artist,self.small)
        line(47,frame.quality,self.small)
        if frame.progress >= 0:
            draw.line((x,61+y,x+123,61+y),1)
            if frame.progress:
                draw.rectangle((x,59+y,x+frame.progress-1,61+y),1)
        return image


def alignment_frame() -> bytes:
    """Full perimeter plus centre and ticks every eight pixels for the printed coupon."""
    from PIL import Image, ImageDraw
    image = Image.new("1", (128,64))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0,0,127,63), outline=1)
    for x in range(7,128,8):
        draw.line((x,0,x,3),1)
        draw.line((127-x,60,127-x,63),1)
    for y in range(7,64,8):
        draw.line((0,y,3,y),1)
        draw.line((124,63-y,127,63-y),1)
    draw.line((51,32,76,32),1)
    draw.line((64,19,64,44),1)
    draw.polygon([(58,12),(64,6),(70,12)], fill=1)
    return pages(image)


def pages(image) -> bytes:
    pixels = image.load()
    return bytes(sum((1 << bit) for bit in range(8) if pixels[col,row+bit])
                 for row in range(0,64,8) for col in range(128))


class SSD1306:
    def __init__(self, bus: int, address: int, flip: bool):
        if not 0 <= bus <= 255 or address not in (0x3C,0x3D):
            raise ValueError("Invalid OLED bus/address")
        self.device = f"/dev/i2c-{bus}"
        self.address, self.flip = address, flip
        self.fd = None
        self.previous = b""

    def write(self, data: bytes) -> None:
        if os.write(self.fd, data) != len(data):
            raise OSError("OLED short write")

    def show(self, data: bytes) -> None:
        if len(data) != 1024:
            raise ValueError("Expected 128x64 monochrome frame")
        first = self.fd is None
        if first:
            import fcntl
            self.fd = os.open(self.device, os.O_RDWR | os.O_CLOEXEC)
            fcntl.ioctl(self.fd, 0x0703, self.address)  # I2C_SLAVE, never FORCE
            self.write(bytes([0,0xAE,0xD5,0x80,0xA8,63,0xD3,0,0x40,0x8D,0x14,0x20,0,
                              0xA0 if self.flip else 0xA1,0xC0 if self.flip else 0xC8,
                              0xDA,0x12,0x81,0x62,0xD9,0xF1,0xDB,0x40,0xA4,0xA6,0x2E]))
        for row in range(8):
            start = row*128
            page = data[start:start+128]
            if self.previous[start:start+128] != page:
                self.write(bytes([0,0x21,0,127,0x22,row,row]))
                for i in range(0,128,16):
                    self.write(bytes([0x40])+page[i:i+16])
        if first:
            self.write(bytes([0,0xAF]))
        self.previous = data

    def close(self, blank=True) -> None:
        if self.fd is not None:
            try:
                if blank:
                    self.write(bytes([0,0xAE]))
            except OSError as exc:
                log.debug("OLED shutdown: %s", type(exc).__name__)
            finally:
                os.close(self.fd)
                self.fd = None
                self.previous = b""


class Display:
    def __init__(self, device: SSD1306, fonts: Path):
        self.device, self.fonts = device, fonts
        self.current: Screen | None = None
        self.changed = asyncio.Event()
        self.status = "waiting"
        self.last = time.monotonic()
        self.stopping = False
        self.align_until = 0.0
        self.task: asyncio.Task | None = None

    @classmethod
    def configured(cls, web_dir: str) -> Display | None:
        if not os.getenv("VEGA_OLED_BUS"):
            return None
        try:
            device = SSD1306(int(os.environ["VEGA_OLED_BUS"]), int(os.getenv("VEGA_OLED_ADDR","0x3c"),0),
                             os.getenv("VEGA_OLED_FLIP")=="1")
        except ValueError:
            log.warning("Invalid SSD1306 configuration, display disabled")
            return None
        return cls(device, Path(web_dir)/"fonts")

    def update(self, snapshot: dict) -> None:
        frame = describe(snapshot)
        if self.current != frame:
            self.current = frame
            self.last = time.monotonic()
            self.changed.set()
            if self.task is None:
                self.task = asyncio.create_task(self.run(), name="oled")

    def align(self) -> bool:
        if self.stopping or self.status not in ("online", "asleep") or not self.current:
            return False
        self.align_until = time.monotonic() + 20
        self.changed.set()
        return True

    async def stop(self) -> None:
        self.stopping = True
        self.changed.set()
        if self.task:
            await self.task

    async def run(self) -> None:
        renderer = None
        retry = 0.0
        while not self.stopping:
            self.changed.clear()
            now = time.monotonic()
            frame = self.current
            wait = None
            try:
                if now < self.align_until and now >= retry:
                    await asyncio.to_thread(self.device.show, alignment_frame())
                    self.status = "online"
                    wait = max(.01, self.align_until - time.monotonic() - .8)
                elif not frame.playing and now-self.last >= IDLE:
                    await asyncio.to_thread(self.device.close)
                    self.status = "asleep"
                elif now < retry:
                    wait = retry-now
                else:
                    if renderer is None:
                        renderer = await asyncio.to_thread(Renderer, self.fonts)
                    def refresh():
                        self.device.show(pages(renderer.image(frame, int(now//45))))
                    await asyncio.to_thread(refresh)
                    self.status = "online"
                    wait = 45 if frame.playing else max(.1, IDLE-(now-self.last))
            except Exception as exc:
                await asyncio.to_thread(self.device.close, False)
                if self.status != "offline":
                    log.warning("OLED unavailable (%s), retrying in %ds", type(exc).__name__, RETRY)
                self.status, retry, wait = "offline", time.monotonic()+RETRY, RETRY
            if self.status == "online":
                await asyncio.sleep(.8)
            try:
                await asyncio.wait_for(self.changed.wait(), wait)
            except asyncio.TimeoutError:
                pass
        await asyncio.to_thread(self.device.close)
