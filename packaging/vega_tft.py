"""Optional TFT via a dedicated Linux fbdev device and a calibrated evdev touchscreen."""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path
import stat
import struct
import time

from PIL import Image, ImageDraw, ImageFont, ImageOps

FONTS = Path(__file__).resolve().parents[1] / "frontend/fonts"
if not FONTS.is_dir():
    FONTS = Path("/usr/share/vega/www/fonts")


def geometry(fixed: bytes, variable: bytes) -> tuple[int, int, int, int]:
    # Linux UAPI linux/fb.h. Respect native alignment and the driver's stride.
    _, _, length, kind, _, visual, _, _, _, stride = struct.unpack_from("@16sLIIIIHHHI", fixed)
    w, h, vw, vh, x, y, bits, gray = struct.unpack_from("=8I", variable)
    rgb = struct.unpack_from("=9I", variable, 32)
    layouts = {16: (11,5,0, 5,6,0, 0,5,0), 32: (16,8,0, 8,8,0, 0,8,0)}
    if (kind or visual != 2 or x or y or gray or rgb != layouts.get(bits)
            or not (240 <= w <= 1024 and 200 <= h <= 768 and w <= vw and h <= vh)
            or not w * (bits // 8) <= stride <= 16384 or length < stride*h):
        raise ValueError("Нужен выделенный TFT TrueColor RGB565 или XRGB8888 от 240×200")
    return w, h, bits, stride


def pixels(image: Image.Image, bits: int) -> bytes:
    if bits == 32:
        return image.convert("RGBA").tobytes("raw", "BGRA")
    # Two lookup tables avoid per-pixel Python loops on the H618.
    from PIL import ImageChops
    r, g, b = image.split()
    hi = ImageChops.add(r.point(lambda v: int(v) & 248), g.point(lambda v: int(v) >> 5))
    lo = ImageChops.add(g.point(lambda v: (int(v) & 28) << 3), b.point(lambda v: int(v) >> 3))
    return Image.merge("LA", (lo, hi)).tobytes()


class Framebuffer:
    def __init__(self, path: str):
        import fcntl
        self.fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        try:
            if not stat.S_ISCHR(os.fstat(self.fd).st_mode):
                raise ValueError("Требуется устройство framebuffer")
            fixed = fcntl.ioctl(self.fd, 0x4602, bytes(128))
            variable = fcntl.ioctl(self.fd, 0x4600, bytes(192))
            self.w, self.h, self.bits, self.stride = geometry(fixed, variable)
        except BaseException:
            self.close()
            raise

    def close(self):
        os.close(self.fd)

    def show(self, image: Image.Image) -> None:
        if image.size != (self.w, self.h):
            raise ValueError("Размер кадра не совпадает с TFT")
        data = pixels(image, self.bits)
        row = self.w * (self.bits // 8)
        if row != self.stride:
            data = b"".join(data[i:i+row].ljust(self.stride, b"\0") for i in range(0, len(data), row))
        os.lseek(self.fd, 0, os.SEEK_SET)
        view = memoryview(data)
        while view:
            written = os.write(self.fd, view)
            if not written:
                raise OSError("Запись кадра TFT прервалась")
            view = view[written:]


def elapsed(value: float) -> str:
    minutes, seconds = divmod(int(max(0, value)), 60)
    return f"{minutes}:{seconds:02d}"


LABELS = {"nextcloud": "Nextcloud", "smb": "SMB", "usb": "USB", "bluetooth": "Bluetooth",
          "radio": "Радио", "airplay": "AirPlay", "dlna": "DLNA", "spotify": "Spotify"}


class Renderer:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.u = min(w / 320, h / 240)
        self.bar = round(43 * self.u)
        self.fonts = {}

    def image(self, state: dict | None, cover=None):
        w, h, u = self.w, self.h, self.u
        image = Image.new("RGB", (w, h), "#111719")
        d = ImageDraw.Draw(image)
        ink, silver, blue, dim = "#12171a", "#e0e5e4", "#abeaff", "#a4b1b5"
        pad = round(12*u)

        def label(x, y, text, size, color, width, bold=False, brand=False, anchor="lm"):
            file = "gelasio-700" if brand else "arimo-700" if bold else "arimo-400"
            key = (file, round(size*u))
            if key not in self.fonts:
                self.fonts[key] = ImageFont.truetype(str(FONTS/(file+".ttf")), key[1])
            font = self.fonts[key]
            text = " ".join(str(text or "")[:128].split())
            if d.textlength(text, font=font) > width:
                low, high = 0, len(text)
                while low < high:
                    mid = (low+high+1)//2
                    if d.textlength(text[:mid]+"…", font=font) <= width:
                        low = mid
                    else:
                        high = mid-1
                text = text[:low]+"…"
            d.text((x, y), text, fill=color, font=font, anchor=anchor)

        header = round(32*u)
        for y in range(header):
            tone = 218 - int(y/header*26) + (y%3)*3
            d.line((0,y,w,y), fill=(tone,tone+3,tone+4))
        label(pad,header/2,"Vega",21,ink,65*u,brand=True)
        label(pad+60*u,header/2,"SU-109",11,ink,54*u,True)
        s = state or {}
        volume = "MUTE" if s.get("muted") else f'{s.get("volume",0)}%'
        label(w-pad,header/2,volume if state else "OFFLINE",14,ink,w/3,True,anchor="rm")
        bottom = h-self.bar
        available = bottom-header-60*u
        side = int(min(available, w*.365))
        top = round(header+(available-side)/2+10*u)
        if cover is not None and state:
            image.paste(ImageOps.fit(cover,(side,side)),(pad,top))
        else:
            d.rectangle((pad,top,pad+side,top+side),fill="#232c30")
            for r in range(side//2-4,9,-4):
                x, y = pad+side/2, top+side/2
                d.ellipse((x-r,y-r,x+r,y+r),fill="#12191e",outline="#364247")
            label(pad+side/2,top+side/2,"109",13,blue,side,True,anchor="mm")
        left = pad*2+side
        space = w-pad-left
        center = top+side/2
        live = s.get("playing") and s.get("output")
        label(left,center-40*u,LABELS.get(s.get("input"),"VEGA"),13,blue,space,True)
        title = s.get("title") or "Готов к работе"
        artist = s.get("artist") or ""
        if not state or not s.get("output"):
            title = "Нет связи" if not state else "Подключите ЦАП"
            artist = "Vega" if not state else "USB Audio"
        label(left,center-12*u,title,17,silver,space,True)
        label(left,center+12*u,artist,14,dim,space)
        label(left,center+39*u,str(s.get("codec") or "").upper().replace("_"," "),12,blue,space,True)
        pos, duration = s.get("position"), s.get("duration") or 0
        y = bottom-round(36*u)
        d.rectangle((pad,y,w-pad,y+3),fill="#354146")
        if pos is not None and duration>0:
            end = pad+round((w-2*pad)*min(1,max(0,pos/duration)))
            d.rectangle((pad,y,end,y+3),fill=blue)
        label(pad,bottom-16*u,elapsed(pos) if pos is not None else "—",12,dim,w/4)
        label(w/2,bottom-16*u,"Играет" if live else "Пауза" if state else "—",13,blue if live else dim,w/2,anchor="mm")
        label(w-pad,bottom-16*u,elapsed(duration) if duration else "—",12,dim,w/4,anchor="rm")
        for i, caption in enumerate(("I◀", "II" if live else "▶", "▶I", "−", "Mute", "+")):
            x0, x1 = round(w*i/6), round(w*(i+1)/6)
            x, y = (x0+x1)/2, bottom+self.bar/2
            d.rectangle((x0+1,bottom+1,x1-1,h-2),fill=blue if i==1 or i==4 and s.get("muted") else silver)
            if i<3 and caption!="II":
                sign = -1 if i==0 else 1
                d.polygon([(x-6*u*sign,y-7*u),(x-6*u*sign,y+7*u),(x+5*u*sign,y)],fill=ink)
                if i!=1:
                    d.line((x+7*u*sign,y-7*u,x+7*u*sign,y+7*u),fill=ink,width=2)
            else:
                label(x,y,caption,13 if i==4 else 19,ink,x1-x0-3,True,anchor="mm")
        return image


class Display:
    def __init__(self, target, client):
        self.target, self.client = target, client
        self.renderer = Renderer(target.w, target.h)
        self.cover = self.key = None
        self.retry = 0.
        self.last = object()

    def update(self, state: dict | None) -> None:
        key = (state or {}).get("art")
        if key != self.key:
            self.key, self.cover, self.retry = key, None, 0.
        if key and self.cover is None and time.monotonic() >= self.retry:
            try:
                with Image.open(io.BytesIO(self.client.cover(key)), formats=("JPEG","PNG","WEBP")) as art:
                    if art.width*art.height > 8_000_000:
                        raise ValueError("Большая обложка")
                    art.thumbnail((320,320))
                    self.cover = art.convert("RGB")
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                logging.warning("Нет обложки TFT (%s)", type(exc).__name__)
                self.retry = time.monotonic()+30
        frame = (state, self.cover is not None)
        if self.last != frame:
            self.target.show(self.renderer.image(state, self.cover))
            self.last = frame


class Touch:
    """Single-touch ABS_X/Y, BTN_TOUCH. Only act on a completed tap in the button strip."""
    def __init__(self, device, renderer):
        from evdev import ecodes
        self.keys = ecodes
        self.axes = {code: device.absinfo(code) for code in (ecodes.ABS_X, ecodes.ABS_Y)}
        if any(not axis or axis.max <= axis.min for axis in self.axes.values()):
            raise ValueError("Настройте однокасательный ввод ABS_X и ABS_Y")
        self.bar = 1 - renderer.bar/renderer.h
        self.coords = {}
        self.down = self.started = None
        self.last = -1.

    def tap(self, events):
        k = self.keys
        for e in events:
            if e.type == k.EV_ABS and e.code in self.axes:
                axis = self.axes[e.code]
                self.coords[e.code] = (e.value-axis.min)/(axis.max-axis.min)
            elif e.type == k.EV_KEY and e.code == k.BTN_TOUCH:
                self.down = bool(e.value)
            elif e.type == k.EV_SYN and e.code == k.SYN_DROPPED:
                self.coords.clear()
                self.down = self.started = None
            elif e.type == k.EV_SYN and e.code == k.SYN_REPORT:
                x, y = self.coords.get(k.ABS_X,-1), self.coords.get(k.ABS_Y,-1)
                slot = min(5,int(x*6)) if 0<=x<=1 and self.bar<=y<=1 else -1
                now = e.timestamp()
                if self.down and self.started is None:
                    self.started = (slot,now)
                elif not self.down and self.started:
                    initial, since = self.started
                    self.started = None
                    if slot == initial and slot>=0 and 0<=now-since<1 and now-self.last>.15:
                        self.last = now
                        yield ("previous","toggle","next","down","toggle_mute","up")[slot]
