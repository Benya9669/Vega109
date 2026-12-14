"""Playback fault detection. A paused or quiet recording is not a failure."""
from __future__ import annotations

import re
import shutil
import time
from collections import deque
from pathlib import Path


class BluetoothWatchdog:
    def __init__(self) -> None:
        self.missing_since: float | None = None
        self.first_graph = 0.0
        self.last_attempt = -1e9
        self.last_state = ""
        self.history: deque[dict] = deque(maxlen=32)

    def observe(self, *, eligible: bool, running: bool, graph_at: float, now: float) -> bool:
        if not eligible or running or graph_at <= 0 or now - graph_at > 20:
            self.missing_since = None
            return False
        if self.missing_since is None:
            self.missing_since = now
            self.first_graph = graph_at
        return now - self.missing_since >= 12 and graph_at > self.first_graph

    def record(self, state: str, codec: str | None) -> None:
        if state != self.last_state:
            self.history.appendleft({"at": int(time.time()), "state": state, "codec": codec})
            self.last_state = state


def pcm_position(card: str | None, root: Path = Path("/proc/asound")) -> int | None:
    """Only trust a single playback PCM on the selected card, never capture."""
    if not card or not re.fullmatch(r"[0-9]+", str(card)):
        return None
    try:
        files = [path for path in (root / f"card{card}").glob("pcm*p/sub*/status")
                 if re.search(r"^state:\s*RUNNING\s*$", path.read_text(encoding="ascii"), re.M)]
        if len(files) != 1:
            return None
        text = files[0].read_text(encoding="ascii")
        if not re.search(r"^state:\s*RUNNING\s*$", text, re.M):
            return None
        position = re.search(r"^hw_ptr\s*:\s*([0-9]+)\s*$", text, re.M)
        return int(position[1]) if position else None
    except (OSError, UnicodeError, ValueError):
        return None


class PcmWatchdog:
    """A silent recording still advances ALSA's hardware playback pointer."""
    def __init__(self) -> None:
        self.key = None
        self.last = None
        self.since = self.check_at = self.graph = 0.0
        self.samples = 0
        self.state = "unknown"

    def observe(self, dac, now: float, graph: float) -> bool:
        key = (dac.uid, dac.alsa_card, dac.node_id) if dac else None
        if key != self.key or not key or graph <= 0 or now-graph > 20 or now-self.check_at > 6:
            self.key, self.state, self.last, self.check_at = key, "unknown", None, 0
        if not key or graph <= 0 or now-graph > 20:
            return False
        if now >= self.check_at:
            self.check_at = now+2
            pos = pcm_position(dac.alsa_card)
            if pos is None or self.last is None or pos != self.last:
                self.state = "moving" if pos is not None and self.last is not None else "unknown"
                self.last, self.since, self.graph, self.samples = pos, now, graph, 1
            else:
                self.samples += 1
                self.state = ("stalled" if self.samples >= 4 and now-self.since >= 12
                              and graph > self.graph else "checking")
        return self.state == "stalled"


def signal_details(snapshot: dict, replaygain: str, flow: list[dict] | None = None) -> list[str]:
    """Describe the selected source only. Never infer bit transparency from rates."""
    player, bt, out = (snapshot[k] for k in ("player", "bluetooth", "output"))
    track = player.get("track") or {}
    fmt, cfg = out["format"], out["hifi"]
    active = snapshot["source"]["active"]
    music = snapshot["music"].get("active")
    lines = []

    def stage(icon: str, title: str, detail: str = "", note: str = "") -> None:
        if flow is not None:
            flow.append({"icon": icon, "title": title, "detail": re.sub(r"(?<=\d)\.(?=\d+ кГц)", ",", detail),
                         "note": note})

    def change(before: int, after: int) -> str:
        return f"{before/1000:g} → {after/1000:g} кГц".replace(".", ",")

    rate = 0
    sent_rate = 0
    if music:
        lines.append({"radio":"Интернет-радио", "airplay":"AirPlay", "dlna":"DLNA",
                      "spotify":"Spotify Connect"}.get(music,"Эфир"))
        stage("radio", lines[0])
    elif active == "bluetooth":
        lines.append("Bluetooth · " + (bt.get("codec") or "кодек неизвестен"))
        lines.append("A2DP · " + ("поток активен" if bt.get("transport_active") else "ожидание"))
        if bt.get("output_link") == "linked":
            lines.append("PipeWire · связь с выбранным выходом активна")
        issue = {"wrong_output":"Поток направлен на другой выход", "missing":"В PipeWire пропал поток телефона",
                 "pcm_stalled":"Остановился счётчик USB-ЦАП", "output_stalled":"Выход PipeWire приостановлен",
                 "recovering":"Восстанавливаем Bluetooth"}.get(bt.get("health"))
        if issue:
            lines.append(issue + (". Проверьте маршрут в диагностике." if not bt.get("auto_reconnect") else ""))
        if bt.get("pcm_state") == "moving":
            lines.append("ALSA · счётчик воспроизведения движется")
        policy = bt.get("codec_policy", "auto")
        if policy != "auto" and policy not in bt.get("codec_options", []):
            lines.append("Для выбранного кодека не найден локальный декодер")
        elif policy != "auto" and bt.get("codec") and bt["codec"].lower().replace(" ", "_") != policy:
            lines.append("Согласован другой кодек. Проверьте поддержку на телефоне и переподключитесь.")
        stage("bt", "Bluetooth", lines[0].partition(" · ")[2] + " · " + lines[1], "\n".join(lines[2:]))
    elif track and active == "nextcloud":
        audio = player["audio_info"]
        rate = audio.get("sample_rate")
        parts = [{"smb":"SMB", "usb":"USB", "podcast":"Подкасты", "webdav":"WebDAV", "yandex":"Яндекс Музыка"}.get(track.get("source"), "Nextcloud"), audio.get("format")]
        if audio.get("bit_depth"):
            parts.append(f'{audio["bit_depth"]} бит')
        if rate:
            parts.append(f"{rate/1000:g} кГц")
        if audio.get("bitrate"):
            parts.append(f'{audio["bitrate"]} кбит/с')
        lines.append(" · ".join(p for p in parts if p))
        stage("library", parts[0], lines[0].partition(" · ")[2])
        pcm = player.get("pcm") or {}
        decoded = {}
        for endpoint, label in (("decoder", "Декодер mpv"), ("output", "Выход mpv")):
            params = pcm.get(endpoint)
            if params:
                channels = params["channels"]
                layout = " · стерео" if channels == 2 else f" · {channels} кан." if channels else ""
                lines.append(f'{label} · PCM {params["format"]} · {params["rate"]/1000:g} кГц{layout}')
                decoded[endpoint] = lines[-1].partition(" · ")[2]
        if pcm.get("output"):
            sent_rate = pcm["output"]["rate"]
            if pcm.get("decoder") and pcm["decoder"]["rate"] != sent_rate:
                lines.append("mpv меняет частоту дискретизации")
        options = []
        if cfg.get("gapless"):
            lines.append("Gapless · " + ("следующий трек подготовлен" if player.get("prefetched") else "без предзагрузки"))
            options.append(lines[-1].replace(" · ", " "))
        lines.append("mpv · ReplayGain " + ("выкл" if cfg["mode"]=="direct" or replaygain=="off" else replaygain))
        options.append(lines[-1].partition(" · ")[2])
        if decoded.get("decoder") and decoded["decoder"] != decoded.get("output"):
            stage("hifi", "Декодер mpv", decoded["decoder"])
        if decoded.get("output") or not decoded:
            stage("hifi", "Выход mpv" if len(set(decoded.values())) > 1 else "mpv", decoded.get("output", ""))
        if flow:
            flow[-1]["note"] = " · ".join(options)
        if sent_rate and pcm.get("decoder") and pcm["decoder"]["rate"] != sent_rate:
            stage("change", "В mpv", change(pcm["decoder"]["rate"], sent_rate))
    else:
        lines.append("Ожидание источника")
        stage("inputs", lines[0])
    if not out["active"]:
        stage("usb", "Подключите USB-ЦАП")
        return lines + ["Подключите USB-ЦАП"]
    effect = ("Прямой режим" if cfg["mode"]=="direct" else
              "EQ неактивен" if not out["equalizer"]["active"] else
              "Параметрический EQ" if cfg["mode"]=="parametric" else "EQ · 8 полос")
    if out["equalizer"]["active"] and cfg["mode"] != "direct":
        if cfg.get("crossfeed") and cfg["mode"] == "parametric":
            effect += " · Crossfeed"
        if cfg.get("loudness"):
            effect += " · Loudness"
    vol = snapshot["volume"]
    lines.append("PipeWire · " + effect + (" · MUTE" if vol["muted"] else f' · {vol["percent"]}%'))
    effects = lines[-1].partition(" · ")[2]
    level = ""
    if not vol["muted"] and vol.get("effective", vol["percent"]) != vol["percent"]:
        level = f'С учётом уровня источника · {vol["effective"]}%'
        lines.append(level)
    stage("eq", "PipeWire", effects, level)
    actual = fmt.get("actual_label") or "нет данных о потоке"
    lines.append("USB-ЦАП · " + actual)
    stage("usb", "USB-ЦАП", actual.removeprefix("ЦАП · "), out["active"].get("description", ""))
    if sent_rate and fmt.get("actual_rate") and player["playing"] and sent_rate != fmt["actual_rate"]:
        lines.append("Частота меняется после mpv")
        stage("change", "После mpv", change(sent_rate, fmt["actual_rate"]))
    elif rate and fmt.get("actual_rate") and player["playing"] and rate != fmt["actual_rate"]:
        lines.append("Частоты файла и выхода различаются")
        if not (sent_rate and pcm.get("decoder") and pcm["decoder"]["rate"] != sent_rate):
            stage("change", "Файл → ЦАП", change(rate, fmt["actual_rate"]))
    if cfg["mode"]=="direct":
        start = len(lines)
        if rate and not music and active == "nextcloud" and player["playing"]:
            if vol["muted"] or vol.get("effective", vol["percent"]) != 100:
                lines.append("Побитовая передача невозможна при изменении громкости")
            elif sent_rate and rate == sent_rate == fmt.get("actual_rate"):
                lines.append("Частоты файла, выхода mpv и ЦАП совпадают")
        lines.append("Побитовое совпадение не проверено")
        stage("diagnostic", "Прямой режим", "\n".join(lines[start:]))
    return lines


def health_lines(report: dict) -> list[str]:
    sys = report["system"]
    lines = []
    if "temperature_c" in sys:
        lines.append(f'Процессор · {sys["temperature_c"]} °C')
    if "load_1m" in sys:
        lines.append(f'Средняя нагрузка за минуту · {sys["load_1m"]}')
    if "MemAvailable" in sys and "MemTotal" in sys:
        lines.append(f'ОЗУ · доступно {sys["MemAvailable"]} из {sys["MemTotal"]} МиБ')
    if "storage_free_mb" in sys:
        lines.append(f'Накопитель · свободно {sys["storage_free_mb"]} из {sys["storage_total_mb"]} МиБ')
    if "wifi_dbm" in sys:
        lines.append(f'Wi-Fi · {sys["wifi_dbm"]} дБм')
    lines.append("SSD1306 · " + {"online":"работает", "asleep":"спит", "offline":"нет связи",
                 "waiting":"ожидание"}.get(report["oled"],"выключен"))
    fade = report.get("output_fade", {})
    if fade.get("error"):
        lines.append("Приглушение · " + fade["error"])
    elif fade.get("switches"):
        lines.append(f'Плавных переключений · {fade["switches"]}')
    if report["bt_pcm"] != "unknown":
        lines.append("Bluetooth → ALSA · " + {"moving":"поток идёт", "checking":"проверка",
                     "stalled":"выход завис"}[report["bt_pcm"]])
    if report["monitor_dbfs"]:
        lines.append("Пик L / R · " + " / ".join(map(str,report["monitor_dbfs"])) + " дБFS")
    return lines


def system_health(storage: str | None = None) -> dict:
    result = {}
    try:
        temp = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
        if -40 <= temp <= 150:
            result["temperature_c"] = round(temp, 1)
    except (OSError, ValueError):
        pass
    try:
        fields = Path("/proc/meminfo").read_text().splitlines()
        for line in fields:
            key, _, value = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                result[key] = int(value.split()[0]) // 1024
        result["load_1m"] = float(Path("/proc/loadavg").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    if storage:
        try:
            usage = shutil.disk_usage(storage)
            result.update(storage_free_mb=usage.free//1048576, storage_total_mb=usage.total//1048576)
        except OSError:
            pass
    try:
        for line in Path("/proc/net/wireless").read_text().splitlines()[2:]:
            parts = line.split()
            if len(parts) >= 4 and parts[0].endswith(":"):
                signal = float(parts[3])
                if -120 <= signal < 0:
                    result["wifi_dbm"] = round(signal)
                    break
    except (OSError, ValueError):
        pass
    return result
