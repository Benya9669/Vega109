from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from .model import UsbDac

_INTERFACE_RE = re.compile(r":(\d+\.\d+)$")
_GENERIC_SERIALS = {
    "",
    "0",
    "0000",
    "000000000000",
    "0123456789",
    "1234567890",
    "123456789",
    "serial",
    "unknown",
    "none",
    "n/a",
    "usb audio",
}


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _norm_hex(value: Any) -> str:
    text = _text(value).lower()
    if text.startswith("0x"):
        text = text[2:]
    return text


def _merge_props(device: dict, node: dict) -> dict:
    props = dict(device or {})
    props.update(node or {})
    return props


def _props_params(obj: dict) -> dict[str, Any]:
    """Extract the SPA Props key/value list from a pw-dump object."""
    info = obj.get("info") or {}
    containers = [info.get("params"), obj.get("params")]
    for container in containers:
        if not isinstance(container, dict):
            continue
        entries = container.get("Props")
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            params = entry.get("params")
            if isinstance(params, dict):
                return params
            if isinstance(params, list):
                result: dict[str, Any] = {}
                for index in range(0, len(params) - 1, 2):
                    key = params[index]
                    if isinstance(key, str):
                        result[key] = params[index + 1]
                if result:
                    return result
    return {}


def _actual_audio_format(device_obj: dict) -> tuple[str, int]:
    props = _props_params(device_obj)
    fmt = _text(props.get("audio.format"))
    if fmt.upper() in ("UNKNOWN", "AUTO"):
        fmt = ""
    try:
        rate = int(props.get("audio.rate") or 0)
    except (TypeError, ValueError):
        rate = 0
    return fmt, max(0, rate)


def parse_device_audio_state(payload: Any, device_id: int) -> tuple[str, int]:
    if isinstance(payload, str):
        import json
        payload = json.loads(payload)
    if not isinstance(payload, list):
        return "", 0
    for obj in payload:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Device":
            continue
        try:
            if int(obj.get("id")) != int(device_id):
                continue
        except (TypeError, ValueError):
            continue
        return _actual_audio_format(obj)
    return "", 0


def parse_hw_params(text: str) -> tuple[str, int]:
    """Read the playback PCM format, ignoring channel count and rate ratios."""
    fmt = re.search(r"^format:\s*([A-Z0-9_]+)[ \t]*$", text, re.M)
    rate = re.search(r"^rate:\s*([0-9]{1,7})(?:\s|$)", text, re.M)
    if not fmt or not rate or int(rate[1]) <= 0:
        return "", 0
    return fmt[1], int(rate[1])


def live_mode_label(dac: UsbDac | None) -> str:
    if not dac:
        return "Подключите USB-ЦАП"
    if dac.state in ("idle", "suspended"):
        return "ЦАП в ожидании · запустите воспроизведение"
    fmt, rate, source = dac.live_mode
    if not fmt or not rate:
        return "Текущий режим ЦАПа недоступен"
    names = {
        "S16_LE": "16 бит", "S24_3LE": "24 бит", "S24_LE": "24 бит в 32",
        "S32_LE": "32 бит", "FLOAT_LE": "32 бит float", "F32_LE": "32 бит float",
        "S16LE": "16 бит", "S24LE": "24 бит", "S24_32LE": "24 бит в 32",
        "S32LE": "32 бит", "F32LE": "32 бит float",
    }
    bits = f"{names[fmt]} ({fmt})" if fmt in names else fmt
    frequency = f"{rate / 1000:g}".replace(".", ",") + " кГц"
    prefix = "ЦАП · ALSA" if source == "alsa" else "Выход PipeWire"
    return f"{prefix} · {bits} · {frequency}"


def _live_mode(info: dict, props: dict, card: str, root: Path | None) -> tuple[str, int, str]:
    if info.get("state") != "running":
        return "", 0, ""
    # Card/PCM numbers only locate this graph's substream. Never use them as UID.
    if root is not None and re.fullmatch(r"[0-9]+", card):
        pcm = _text(props.get("alsa.device", props.get("api.alsa.pcm.device")))
        sub = _text(props.get("alsa.subdevice", props.get("api.alsa.pcm.subdevice")))
        if all(not n or re.fullmatch(r"[0-9]+", n) for n in (pcm, sub)):
            try:
                # If an index is missing, accept only an unambiguous playback endpoint.
                paths = list((root / f"card{card}").glob(f"pcm{pcm or '*'}p/sub{sub or '*'}/hw_params"))
                if len(paths) == 1:
                    fmt, rate = parse_hw_params(paths[0].read_text(encoding="ascii"))
                    if fmt:
                        return fmt, rate, "alsa"
            except (OSError, UnicodeError):
                # The device may have disappeared between pw-dump and the read.
                pass
    return negotiated_format(info)


def negotiated_format(info: dict) -> tuple[str, int, str]:
    """Use only the negotiated Format, never EnumFormat, Props or the graph clock."""
    params = info.get("params")
    formats = params.get("Format") if isinstance(params, dict) else None
    if isinstance(formats, list) and len(formats) == 1 and isinstance(formats[0], dict):
        fmt = formats[0].get("format")
        rate = _int(formats[0].get("rate"))
        if isinstance(fmt, str) and re.fullmatch(r"[SFU][0-9][A-Za-z0-9_]*", fmt) and rate > 0:
            return fmt, rate, "pipewire"
    return "", 0, ""


def parse_pw_dump(payload: Any, *, asound_root: Path | None = None) -> list[UsbDac]:
    """Extract playback-capable USB sinks from a pw-dump document.

    The function deliberately ignores Bluetooth sinks, HDMI/DisplayPort,
    microphones, virtual sinks and PipeWire's own internal nodes.
    """
    if isinstance(payload, str):
        import json

        payload = json.loads(payload)
    if not isinstance(payload, list):
        return []

    devices_by_id: dict[str, dict] = {}
    device_objects_by_id: dict[str, dict] = {}
    for obj in payload:
        if not isinstance(obj, dict):
            continue
        if obj.get("type") != "PipeWire:Interface:Device":
            continue
        props = ((obj.get("info") or {}).get("props") or {})
        if isinstance(props, dict):
            devices_by_id[str(obj.get("id"))] = props
            device_objects_by_id[str(obj.get("id"))] = obj

    found: list[UsbDac] = []
    for obj in payload:
        if not isinstance(obj, dict):
            continue
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info") or {}
        node_props = info.get("props") or {}
        if not isinstance(node_props, dict):
            continue
        device_id = node_props.get("device.id")
        device_props = devices_by_id.get(str(device_id), {}) if device_id is not None else {}
        device_obj = device_objects_by_id.get(str(device_id), {}) if device_id is not None else {}
        props = _merge_props(device_props, node_props)

        media_class = _text(props.get("media.class"))
        if media_class != "Audio/Sink":
            continue
        if _truthy(props.get("node.virtual")):
            continue

        node_name = _text(props.get("node.name"))
        description = (
            _text(props.get("node.description"))
            or _text(props.get("node.nick"))
            or _text(props.get("alsa.card_name"))
            or node_name
            or "USB DAC"
        )
        api = _text(props.get("device.api")).lower()
        driver = _text(props.get("alsa.driver_name") or props.get("api.alsa.driver_name")).lower()
        bus = _text(props.get("device.bus")).lower()
        bus_path = _text(
            props.get("device.bus_path")
            or props.get("device.sysfs.path")
            or props.get("api.alsa.path")
        )
        card_name = _text(props.get("alsa.card_name") or props.get("api.alsa.card_name"))
        lowered = " ".join((node_name, description, card_name, api)).lower()
        if api == "bluez5" or "bluez" in node_name.lower():
            continue
        if any(token in lowered for token in ("hdmi", "displayport", "vega_silent", "null-sink")):
            continue
        if _truthy(props.get("node.passive")):
            continue

        is_usb = (
            bus == "usb"
            or driver == "snd_usb_audio"
            or "snd_usb_audio" in driver
            or "usb-" in bus_path.lower()
            or "/usb" in bus_path.lower()
        )
        is_alsa = api == "alsa" or "alsa" in node_name.lower() or bool(card_name)
        if not (is_usb and is_alsa):
            continue
        # A sink must expose at least one output.  PipeWire models capture-only
        # devices as Audio/Source, so reaching this point is already a good
        # indication; this additionally filters malformed profile nodes when
        # the channel count is explicitly present.
        channel_raw = props.get("audio.channels") or props.get("api.alsa.channels")
        if channel_raw is not None:
            try:
                if int(channel_raw) == 0:
                    continue
            except (TypeError, ValueError):
                pass

        serial = _text(props.get("device.serial") or props.get("api.alsa.card.serial"))
        vendor = _norm_hex(
            props.get("device.vendor.id")
            or props.get("api.alsa.card.vendor_id")
            or props.get("device.vendor")
        )
        product = _norm_hex(
            props.get("device.product.id")
            or props.get("api.alsa.card.product_id")
            or props.get("device.product")
        )
        iface_match = _INTERFACE_RE.search(bus_path)
        interface = iface_match.group(1) if iface_match else _text(props.get("api.alsa.pcm.interface")) or None
        meaningful_serial = serial.lower() not in _GENERIC_SERIALS and len(serial) >= 4
        if meaningful_serial:
            identity = f"usb:{vendor or '?'}:{product or '?'}:s:{serial}"
        else:
            identity = f"usb:{vendor or '?'}:{product or '?'}:p:{bus_path or node_name}"
            if interface:
                identity += f":i:{interface}"
        uid = "dac-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]

        actual_format, actual_rate = _actual_audio_format(device_obj)
        card = next((_text(props.get(key)) for key in ("api.alsa.pcm.card", "alsa.card", "api.alsa.card")
                     if _text(props.get(key))), "")
        found.append(
            UsbDac(
                uid=uid,
                node_id=_int(obj.get("id")),
                node_name=node_name,
                description=description,
                device_id=_int(device_id) if device_id is not None else None,
                serial=serial or None,
                vendor_id=vendor or None,
                product_id=product or None,
                usb_path=bus_path or None,
                interface=interface,
                alsa_card=card or None,
                priority=_int(props.get("priority.session")),
                state=_text(info.get("state")),
                actual_format=actual_format,
                actual_rate=actual_rate,
                live_mode=_live_mode(info, props, card, asound_root),
            )
        )

    # Identical unnamed dongles can produce the same identity.  Keep the
    # serial-based identity for named devices, but disambiguate duplicates by
    # USB path so that two simultaneously connected dongles never collapse.
    seen: dict[str, int] = {}
    for dac in found:
        seen[dac.uid] = seen.get(dac.uid, 0) + 1
    for dac in found:
        if seen[dac.uid] > 1:
            suffix = hashlib.sha256((dac.usb_path or dac.node_name).encode("utf-8")).hexdigest()[:8]
            dac.uid = f"{dac.uid}-{suffix}"

    found.sort(key=lambda d: ((d.usb_path or ""), (d.vendor_id or ""), (d.product_id or ""), d.node_name))
    return found


def dac_sort_key(dac: UsbDac) -> tuple:
    return (dac.usb_path or "", dac.vendor_id or "", dac.product_id or "", dac.node_name)


@dataclass
class Selection:
    active: Optional[UsbDac]
    preferred_missing: bool = False
    changed: bool = False
    reason: str = ""


def select_dac(
    devices: Iterable[UsbDac],
    *,
    mode: str,
    preferred_uid: Optional[str],
    last_uid: Optional[str],
    previous_uids: Optional[set[str]] = None,
    initial: bool = False,
    current_uid: Optional[str] = None,
) -> Selection:
    """Deterministic output selection.

    In auto mode a newly appeared USB DAC takes over.  On a cold start the
    last used device wins, then the lowest physical USB path.  A pinned device
    stays selected while present; if it disappears the player falls back to
    the last device (or the deterministic reserve) and reports that state.
    """
    ordered = sorted(list(devices), key=dac_sort_key)
    by_uid = {d.uid: d for d in ordered}
    if not ordered:
        return Selection(None, preferred_missing=bool(mode == "pinned" and preferred_uid), changed=current_uid is not None, reason="no_dac")

    previous = set(previous_uids or ())
    if mode == "pinned" and preferred_uid:
        if preferred_uid in by_uid:
            active = by_uid[preferred_uid]
            return Selection(active, False, active.uid != current_uid, "pinned")
        fallback = by_uid.get(last_uid or "") or ordered[0]
        return Selection(fallback, True, fallback.uid != current_uid, "preferred_missing")

    if initial or not previous:
        active = by_uid.get(last_uid or "") or ordered[0]
        return Selection(active, False, active.uid != current_uid, "startup")

    new = [d for d in ordered if d.uid not in previous]
    if new:
        active = new[0]
        return Selection(active, False, active.uid != current_uid, "new_device")

    active = by_uid.get(last_uid or "") or by_uid.get(current_uid or "")
    if active is None:
        active = ordered[0]
    return Selection(active, False, active.uid != current_uid, "kept")
