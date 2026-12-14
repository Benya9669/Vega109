"""Configuration shared by the installer, authenticated remotes and local service."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

SOCKET = Path("/run/vega-control.sock")
CORE = {"nextcloud", "webdav", "radio", "podcast", "usb", "spotify", "convolution"}
LABELS = {
    "nextcloud":"Nextcloud Music", "smb":"SMB / NAS", "usb":"USB-накопители",
    "webdav":"WebDAV", "radio":"Интернет-радио", "podcast":"Подкасты",
    "bluetooth":"Bluetooth", "ldac":"Декодер LDAC", "airplay":"AirPlay",
    "dlna":"DLNA · приёмник", "spotify":"Spotify Connect", "convolution":"Коррекция помещения",
    "mdns":"Поиск Vega в сети", "oled":"OLED SSD1306", "panel":"Панель GPIO / TFT",
    "mqtt":"Home Assistant · MQTT",
}
FUTURE = {"yandex":("Яндекс Музыка","Интеграция пока недоступна · используйте Bluetooth"),
          "qobuz":("Qobuz","Нет интеграции Qobuz Connect"),
          "tidal":("TIDAL","Нет интеграции TIDAL Connect")}


def catalogue(app) -> dict:
    cfg = app.config
    rows = []
    for key, title in LABELS.items():
        installed = cfg.installed(key)
        reason = ""
        if key == "spotify" and not installed:
            reason = "Требуется установка librespot"
        if key == "ldac" and not cfg.enabled("bluetooth"):
            reason = "Сначала включите Bluetooth"
        if key in {"mqtt", "panel", "oled"} and installed and not Path(f"/etc/vega/{key}.conf").exists():
            reason = "Требуется настройка оборудования" if key != "mqtt" else "Укажите брокер и ключ пульта"
        if key == "convolution":
            reason = "Только в режиме параметрического EQ" if installed else "Установите проверенный импульс room.wav"
        group = ("Медиатека" if key in {"nextcloud","smb","usb","webdav","radio","podcast"} else
                 "Приём звука" if key in {"bluetooth","ldac","airplay","dlna","spotify"} else
                 "Оборудование и сеть")
        rows.append({"id": key, "title": title, "installed": installed,
                     "enabled": cfg.enabled(key), "group": group, "locked": key == "ldac" and bool(reason),
                     "reason": reason or ("" if installed else "Установите через TUI")})
    rows.extend({"id": key, "title": title, "installed": False, "enabled": False,
                 "reason": reason, "pending": True, "group": "В разработке"} for key,(title,reason) in FUTURE.items())
    return {"items": rows, "managed": SOCKET.is_socket(), "disabled": sorted(cfg.disabled),
            "power": Path("/etc/vega/allow-power").is_file()}


async def control(payload: dict) -> dict:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(SOCKET), 4)
        try:
            writer.write(json.dumps(payload, allow_nan=False).encode()+b"\n")
            await writer.drain()
            reply = json.loads(await asyncio.wait_for(reader.readline(), 35))
        finally:
            writer.close()
            await writer.wait_closed()
    except (OSError, ValueError, TimeoutError) as exc:
        raise ValueError("Служба управления недоступна. Проверьте vega-control.socket.") from exc
    if not reply.get("ok"):
        raise ValueError(reply.get("error", "Операция отклонена"))
    return reply

# Only portable sound preferences. No credentials, device names, network URLs or sessions.
def preferences(app, values: dict) -> dict:
    from . import hifi
    if not isinstance(values, dict):
        raise ValueError("Ожидаются настройки Vega")
    current = {key: values.get(key) for key in hifi.PROFILE_KEYS}
    current["hifi"] = app._read_profile(current)
    current["source_levels"] = hifi.source_levels(values.get("source_levels", {}))
    for key in ("dac_profiles","dac_profiles_b"):
        profiles = values.get(key,{})
        if not isinstance(profiles,dict) or len(profiles)>64:
            raise ValueError("Проверьте профили ЦАП")
        current[key] = {}
        for uid, data in profiles.items():
            if not isinstance(uid,str) or not 1<=len(uid)<=512:
                raise ValueError("Проверьте UID ЦАП")
            profile = app._read_profile(data)
            current[key][uid] = {field:data[field] for field in hifi.PROFILE_KEYS}
            current[key][uid]["hifi"] = profile
    for key in ("bt_recovery","auto_resume_nextcloud"):
        if type(values.get(key)) is not bool:
            raise ValueError("Проверьте настройки восстановления")
        current[key] = values[key]
    return current
