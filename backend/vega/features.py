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


KIT = Path("/opt/vega/modules/packaging/add-module.sh")
JOB = Path("/run/vega-module-job.json")
INSTALLABLE = (set(LABELS) - CORE) | {"spotify"}
STAGES = {
    "pending":"Подготовка установки",
    "refresh":"Обновление списка пакетов APT",
    "packages":"Загрузка и установка зависимостей",
    "setup":"Проверка компонентов и настройка служб",
    "restart":"Перезапуск Vega и проверка запуска",
}
FAILURES = {
    "pending":"Не удалось начать установку. Проверьте состав модулей.",
    "refresh":"Не удалось обновить APT. Проверьте интернет и доступность репозиториев.",
    "packages":"APT не смог установить пакеты. Проверьте место, репозитории и занятость APT.",
    "setup":"Не удалось настроить службы. Проверьте совместимость оборудования.",
    "restart":"Не удалось подтвердить запуск Vega. Проверьте список модулей.",
}


def installation() -> dict | None:
    try:
        job = json.loads(JOB.read_text())
        key, stage = job["module"], job["stage"]
        if key not in INSTALLABLE or not isinstance(stage, str):
            return None
    except (OSError,ValueError,TypeError,KeyError):
        return None
    if stage == "done":
        text = "Модуль установлен"
    elif stage.startswith("failed-"):
        text = FAILURES.get(stage[7:], "Ошибка установки")
        if key == "spotify" and stage == "failed-packages":
            text += " Для Spotify нужен librespot в настроенных репозиториях."
    elif stage in STAGES:
        text = STAGES[stage]
    else:
        return None
    return {"module":key,"stage":stage,"busy":stage in STAGES,"message":LABELS[key]+" · "+text}


def installable(key: str, cfg) -> bool:
    return (key in INSTALLABLE and not cfg.installed(key) and KIT.is_file() and SOCKET.is_socket()
            and (key != "ldac" or cfg.enabled("bluetooth"))
            and not (key == "airplay" and Path("/etc/vega/keep-system-airplay").exists()))


def install_note(key: str) -> str:
    return {
        "airplay":"Отдельная служба Shairport Sync будет отключена. Vega запустит приёмник по запросу.",
        "dlna":"Отдельная служба GMediaRender будет отключена. Vega запустит приёмник по запросу.",
        "bluetooth":"Vega настроит BlueZ и WirePlumber и отключит BlueALSA. Соединения Bluetooth прервутся.",
        "ldac":"Vega проверит локальный декодер LDAC 1.6.9 и перезапустит WirePlumber.",
        "spotify":"Нужен librespot в репозиториях платы. Отдельная служба librespot будет отключена.",
        "mdns":"Vega включит Avahi и объявит плеер в локальной сети.",
        "smb":"Vega добавит службу подключения NAS только для чтения.",
        "oled":"После установки потребуется настроить шину и адрес дисплея.",
        "panel":"После установки потребуются настройка GPIO и ключ пульта.",
        "mqtt":"После установки потребуются адрес брокера и ключ пульта.",
    }[key]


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
        available = installable(key, cfg)
        if key == "airplay" and not installed and Path("/etc/vega/keep-system-airplay").exists():
            reason = "Сохранён отдельный системный AirPlay"
        if available:
            reason = "Нужен пакет librespot в APT" if key == "spotify" else ""
        rows.append({"id": key, "title": title, "installed": installed, "installable":available,
                     "enabled": cfg.enabled(key), "group": group, "locked": key == "ldac" and bool(reason),
                     "reason": reason or ("" if installed or available else "Установите через TUI")})
    rows.extend({"id": key, "title": title, "installed": False, "enabled": False,
                 "reason": reason, "pending": True, "group": "В разработке"} for key,(title,reason) in FUTURE.items())
    return {"items": rows, "managed": SOCKET.is_socket(), "disabled": sorted(cfg.disabled),
            "power": Path("/etc/vega/allow-power").is_file(), "job":installation()}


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
