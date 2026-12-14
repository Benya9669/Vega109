"""A separate, revocable controller. Never expose the full device snapshot."""
import hashlib
import hmac
import secrets

from .app import ApiError, VegaApp


def configure(vega: VegaApp, data: dict) -> dict:
    settings = vega.state.settings
    if "hours" in data:
        hours = data["hours"]
        if type(hours) is not int or hours not in (0, 1, 6, 12, 24):
            raise ApiError("Недопустимый интервал")
        settings["index_hours"] = hours
        vega.index_due.clear()
        result = {"hours": hours}
    else:
        scope = data.get("scope")
        if scope not in ("read", "control", "off"):
            raise ApiError("Выберите права доступа")
        token = secrets.token_urlsafe(32) if scope != "off" else ""
        settings["controller"] = {"scope": scope, "digest": digest(token) if token else ""}
        result = {"scope": scope, "token": token}
    vega.state.touch()
    vega.notify()
    return result


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def allowed(settings: dict, header: str, write: bool) -> bool:
    cfg = settings.get("controller", {})
    return (header.startswith("Bearer ") and len(header) == 50 and
            cfg.get("scope") in (("control",) if write else ("read", "control")) and
            hmac.compare_digest(cfg.get("digest", ""), digest(header[7:])))


def current_art(s: dict) -> str:
    if s["music"]["active"]:
        return ""
    bt = s["source"]["active"] == "bluetooth"
    player = s["bluetooth"]["avrcp"] if bt else s["player"]
    return str((player.get("track") or {}).get("cover_art") or "")


def status(s: dict, *, route_ready: bool = False) -> dict:
    bt = s["source"]["active"] == "bluetooth"
    external = s["music"]["active"]
    player = s["bluetooth"]["avrcp"] if bt else s["player"]
    track = player.get("track") or {}
    playing = s["bluetooth"]["streaming"] if bt else player["playing"]
    source = external or s["source"]["active"]
    actual = track.get("source", source) if source == "nextcloud" else source
    output = s["output"]["active"]
    level = s["volume"]
    position = player.get("position")
    if bt and position is not None:
        position /= 1000
    quality = s["bluetooth"].get("codec") if bt else player.get("audio_info", {}).get("format")
    cover = current_art(s)
    # A listening receiver alone need not have a running stream.
    active = (output or {}).get("state") == "running" if external else playing
    return {"source": source, "input": actual,
            "mode": external or s["source"]["mode"],
            "playing": bool(external or playing), "volume": level["percent"],
            "muted": level["muted"], "limit": level["max"],
            "title": s["music"]["label"] if external else track.get("title", ""),
            "artist": "" if external else track.get("artist", ""),
            "position": None if external else position,
            "duration": 0 if external else player.get("duration") or track.get("duration") or 0,
            "codec": "LIVE" if external else quality or "",
            "art": digest(cover) if cover else "",
            "output": bool(output),
            "route_fault": bool(s["output"].get("route_error") or not route_ready),
            "amp_request": bool(output and route_ready and active and level["effective"] > 0
                                and not level["muted"] and not s["output"].get("route_error"))}


async def command(vega: VegaApp, data: dict) -> None:
    action = data.get("action")
    if action == "adjust" and type(data.get("value")) is int and abs(data["value"]) <= 3:
        await vega.set_volume(volume=vega.state.settings["volume"] + data["value"])
    elif action == "volume":
        level = data.get("value")
        if type(level) is not int or not 0 <= level <= 100:
            raise ApiError("Нужна громкость от 0 до 100")
        await vega.set_volume(volume=level)
    elif action == "source":
        source = data.get("value")
        if source in ("auto", "nextcloud", "bluetooth"):
            await vega.set_source_mode(source)
        elif source in ("radio", "airplay", "spotify", "dlna"):
            if vega.inputs.kind != source:
                stations = vega.state.settings["stations"]
                station = stations[0]["id"] if source == "radio" and stations else None
                await vega.music_command({"action": "start", "kind": source, "id": station})
        else:
            raise ApiError("Неизвестный вход")
    elif action == "toggle_mute":
        await vega.set_volume(muted=not vega.state.settings["muted"])
    elif action == "mute" and type(data.get("value")) is bool:
        await vega.set_volume(muted=data["value"])
    elif action in ("play", "pause", "toggle", "previous", "next"):
        if vega.inputs.kind:
            if action not in ("pause", "toggle"):
                raise ApiError("Управление на отправителе", 409)
            await vega.music_command({"action": "stop"})
        elif vega.active_source == "bluetooth":
            if action == "toggle":
                action = "pause" if vega.bluetooth.streaming else "play"
            await vega.bluetooth_action(action)
        else:
            await getattr(vega, "player_" + action)()
    else:
        raise ApiError("Неизвестная команда")
