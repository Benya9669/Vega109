"""Validated playback options and a stereo PipeWire filter-chain client."""
from __future__ import annotations

import math
from pathlib import Path
import struct
import wave
import re

LABELS = {"PK": "bq_peaking", "LS": "bq_lowshelf", "HS": "bq_highshelf"}
DEFAULT = {"filter_types": ["PK"] * 10, "mode": "graphic", "balance": 0, "loudness": False, "match_rate": False,
           "gapless": False, "crossfeed": False, "bands": [[90, 0.7, 0], [1000, 1, 0], [8000, 0.7, 0]]}
EXTRA = [[freq, 1, 0] for freq in (31, 63, 250, 500, 2000, 4000, 16000)]
SOURCES = ("yandex", "nextcloud", "smb", "usb", "bluetooth", "radio", "airplay", "dlna", "spotify", "podcast", "webdav")
PROFILE_KEYS = ("hifi", "dac_format", "dac_rate", "equalizer_gains", "replaygain")


def source_levels(data: dict) -> dict:
    if (not isinstance(data, dict) or set(data).difference(SOURCES)
            or any(type(v) is not int or not 0 <= v <= 100 for v in data.values())):
        raise ValueError("Уровни источников должны быть от 0 до 100%")
    return {key: data.get(key, 100) for key in SOURCES}


def options(data: dict) -> dict:
    if not isinstance(data, dict) or set(data) - set(DEFAULT):
        raise ValueError("Неизвестный параметр Hi-Fi")
    cfg = {**DEFAULT, **data}
    if cfg["mode"] not in ("graphic", "direct", "parametric"):
        raise ValueError("Неизвестный режим обработки")
    if type(cfg["balance"]) is not int or not -100 <= cfg["balance"] <= 100:
        raise ValueError("Баланс от −100 до 100")
    if any(type(cfg[k]) is not bool for k in ("match_rate", "gapless", "loudness", "crossfeed")):
        raise ValueError("Неверное значение переключателя")
    if not isinstance(cfg["bands"], list) or len(cfg["bands"]) not in (3,10):
        raise ValueError("Задайте 3 или 10 полос")
    types = cfg["filter_types"]
    if (not isinstance(types, list) or len(types) != 10
            or any(not isinstance(kind, str) or kind not in LABELS for kind in types)):
        raise ValueError("Выберите PK, LS или HS для каждой из десяти полос")
    cfg["filter_types"] = types.copy()
    for band in cfg["bands"]:
        if (not isinstance(band, list) or len(band) != 3
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in band)
                or not (20 <= band[0] <= 20000 and 0.1 <= band[1] <= 10 and -12 <= band[2] <= 12)):
            raise ValueError("Полоса принимает 20–20000 Гц, Q 0,1–10 и усиление ±12 дБ")
    if len(cfg["bands"]) == 3:
        cfg["bands"] = [*cfg["bands"], *[band.copy() for band in EXTRA]]
    return cfg


def import_filters(text: str) -> dict:
    """Parse Equalizer APO parametric filters. Vega manages headroom."""
    if not isinstance(text, str) or not text.strip() or len(text) > 8192:
        raise ValueError("Вставьте до 8192 символов из ParametricEQ.txt")
    number = r"([-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))"
    found, types = [], []
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.partition("#")[0].strip()
        if not line or re.fullmatch(rf"Preamp:\s*{number}\s*dB", line, re.I):
            continue
        if re.fullmatch(r"Filter\s+\d+:\s*OFF\b.*", line, re.I):
            continue
        match = re.fullmatch(rf"Filter\s+\d+:\s*ON\s+(PK|[LH]SC?)\s+Fc\s+{number}\s*Hz\s+"
                             rf"Gain\s+{number}\s*dB\s+Q\s+{number}", line, re.I)
        if not match:
            raise ValueError(f"Строка {i}. Допустимы PK, LS, LSC, HS и HSC с указанием Q")
        freq, gain, q = map(float, match.groups()[1:])
        found.append([freq, q, gain])
        types.append(match[1].upper()[:2])
    if not 1 <= len(found) <= 10:
        raise ValueError("Нужно от 1 до 10 включённых фильтров")
    return options({"bands": found + options({})["bands"][len(found):],
                    "filter_types": types + ["PK"]*(10-len(types))})


def _shelf_db(x: float, q: float, a: float) -> float:
    # RBJ shelf magnitude, x = squared ratio of prewarped frequencies.
    damping = a*x/(q*q)
    return 10*math.log10(a*a*((a-x)**2+damping)/((1-a*x)**2+damping))


def _headroom(label: str, freq: float, q: float, gain: float) -> float:
    # High-Q shelves can overshoot even for a cut. The stationary points
    # are reciprocal roots of b*(x²+1) = 2*(1+a²)*x.
    if label == "bq_peaking" or q*q <= .5 or not gain:
        return max(0, gain)
    a = 10**(gain/40)
    b, c = a*(2-1/q**2), 1+a*a
    x = b/(c+math.sqrt(c*c-b*b))
    return max(0, gain, _shelf_db(x,q,a), _shelf_db(1/x,q,a))


def preview(data: dict) -> dict:
    """EQ magnitude before attenuation and loudness, at 48 kHz."""
    if "text" in data:
        cfg = import_filters(data["text"])
    else:
        cfg = options({"bands": data.get("bands"), "filter_types": data.get("filter_types", DEFAULT["filter_types"])})
    filters, _ = peq_controls(cfg, 80)
    curve = []
    for i in range(151):
        t = math.tan(math.pi * 20 * 1000**(i/150) / 48000)
        db = 0.0
        for label, freq, q, gain in filters:
            x = (t / math.tan(math.pi * freq / 48000))**2
            a = 10**(gain/40)
            if label == "bq_peaking":
                d = (1-x)**2
                db += 10*math.log10((d+x*(a/q)**2)/(d+x/(q*a)**2))
            else:
                db += _shelf_db(x if label == "bq_lowshelf" else 1/x, q, a)
        curve.append(round(db,2))
    return {"bands": cfg["bands"], "filter_types": cfg["filter_types"], "curve": curve,
            "headroom": sum(_headroom(*f) for f in filters)}


def compensation(volume: int) -> float:
    """Full compensation up to 20%, none at 80%. 5% steps bound live updates."""
    return max(0, min(12, (82 - volume) // 5)) / 12


def graphic_gains(gains: list[float], loudness: bool, volume: int = 0) -> list[float]:
    # Attenuate the midrange instead of adding gain to already loud bass.
    if not loudness:
        return gains
    scale = compensation(volume)
    return [max(-12, gain - cut * scale) for gain, cut in zip(gains, (0, 2, 4, 5, 5, 4, 3, 3))]


def channels(volume: int, balance: int) -> tuple[int, int]:
    return (round(volume * (100 - max(0, balance)) / 100),
            round(volume * (100 + min(0, balance)) / 100))


def peq_controls(cfg: dict, volume: int) -> tuple[list, float]:
    filters = [(LABELS[kind], *band) for kind, band in zip(cfg["filter_types"], cfg["bands"]) if band[2] != 0]
    if cfg["loudness"]:
        scale = compensation(volume)
        filters.extend([("bq_lowshelf", 150, 0.7, 5 * scale), ("bq_highshelf", 7000, 0.7, 2 * scale)])
    attenuation = 10 ** (-sum(_headroom(*f) for f in filters) / 20)
    return filters, attenuation


def loudness_params(cfg: dict, volume: int) -> list:
    """Update both shelves and headroom together, keeping the running topology."""
    filters, attenuation = peq_controls(cfg, volume)
    values = []
    for side in ("L", "R"):
        values.extend([side+"pre:Gain 1", attenuation])
        for i in range(len(filters)-2, len(filters)):
            values.extend([f"{side}{i}:Gain", filters[i][-1]])
    return values


def room_impulse(path: Path = Path("/etc/vega/room.wav")) -> str:
    """Only short, root-provisioned stereo impulses with no possible peak gain."""
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        stat = path.stat()
        if stat.st_uid or stat.st_mode & 0o022 or stat.st_size > 65536:
            return ""
        with wave.open(str(path), "rb") as wav:
            n = wav.getnframes()
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (2, 2, 48000) or not 1 <= n <= 4096:
                return ""
            samples = struct.unpack(f"<{2*n}h", wav.readframes(n))
            if all(0 < sum(map(abs, samples[i::2])) <= 32768 for i in range(2)):
                return str(path)
    except (OSError, EOFError, wave.Error, struct.error):
        return ""
    return ""


def filter_config(cfg: dict, target: str, volume: int = 0, room: str = "") -> dict:
    filters, attenuation = peq_controls(cfg, volume)
    nodes, links, inputs, outputs = [], [], [], []
    for side in ("L", "R"):
        prev = side + "pre"
        nodes.append({"type": "builtin", "label": "mixer", "name": prev,
                      "control": {"Gain 1": attenuation}})
        inputs.append(prev + ":In 1")
        for idx, (label, freq, q, gain) in enumerate(filters):
            name = f"{side}{idx}"
            nodes.append({"type": "builtin", "label": label, "name": name,
                          "control": {"Freq": freq, "Q": q, "Gain": gain}})
            links.append({"output": prev + ":Out", "input": name + ":In"})
            prev = name
        if room and cfg["mode"] == "parametric":
            name = side + "room"
            nodes.append({"type":"builtin", "label":"convolver", "name":name,
                          "config":{"filename":room, "channel":int(side == "R"), "blocksize":256}})
            links.append({"output":prev + ":Out", "input":name + ":In"})
            prev = name
        outputs.append(prev + ":Out")
    if cfg.get("crossfeed") and cfg["mode"] == "parametric":
        # Each ear receives the opposite channel through a 700 Hz low-pass.
        # Both inputs come from the already equalized, attenuated channels.
        stereo, outputs = outputs, []
        for i, side in enumerate(("L", "R")):
            low, mix = side+"low", side+"mix"
            nodes.extend([
                {"type":"builtin", "label":"bq_lowpass", "name":low,
                 "control":{"Freq":700, "Q":0.7}},
                {"type":"builtin", "label":"mixer", "name":mix,
                 "control":{"Gain 1":0.82, "Gain 2":0.18}},
            ])
            links.extend([
                {"output":stereo[i], "input":mix+":In 1"},
                {"output":stereo[1-i], "input":low+":In"},
                {"output":low+":Out", "input":mix+":In 2"},
            ])
            outputs.append(mix+":Out")
    args = {"node.description": "Vega PEQ", "audio.channels": 2, "audio.position": ["FL", "FR"],
            "filter.graph": {"nodes": nodes, "links": links, "inputs": inputs, "outputs": outputs},
            "capture.props": {"node.name": "vega_eq", "media.class": "Audio/Sink"},
            "playback.props": {"node.name": "vega_peq_playback", "node.passive": True,
                               "node.dont-fallback": True, "target.object": target}}
    modules = [{"name": "libpipewire-module-" + name}
               for name in ("protocol-native", "client-node", "adapter")]
    modules.append({"name": "libpipewire-module-filter-chain", "args": args})
    return {"context.properties": {"log.level": 1},
            "context.spa-libs": {"audio.convert.*": "audioconvert/libspa-audioconvert",
                                 "support.*": "support/libspa-support"},
            "context.modules": modules}
