from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from aiohttp import ClientError, web

from . import __version__, features, integration, upgrade
from .app import ApiError, VegaApp
from . import hifi, podcasts
from .smb import CONTENT_TYPES
from .webdav import DavError
from .yandex import MusicError
from .model import Track
from .nextcloud import FLAC_STREAMINFO_PREFIX_SIZE, NextcloudError, flac_stream_info
from .state import redact
from .streaming import chunks

log = logging.getLogger("vega.web")

COOKIE = "vega_session"
PUBLIC_API = {
    "/api/health",
    "/api/auth/status",
    "/api/auth/setup",
    "/api/auth/login",
}


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(
        data,
        status=status,
        dumps=lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":")),
    )


def _error(message: str, status: int = 400, *, hint: str = "", code: str = "") -> web.Response:
    return _json({"error": {"message": message, "hint": hint, "code": code}}, status)


def _session_cookie(request: web.Request) -> str | None:
    return request.cookies.get(COOKIE)


def _set_session(response: web.StreamResponse, request: web.Request, token: str) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=30 * 24 * 3600,
        httponly=True,
        samesite="Lax",
        secure=request.secure,
        path="/",
    )


def _clear_session(response: web.StreamResponse) -> None:
    response.del_cookie(COOKIE, path="/")


async def _body(request: web.Request) -> dict:
    if not request.can_read_body:
        return {}
    try:
        data = await request.json()
    except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
        raise ApiError("Некорректный JSON")
    if not isinstance(data, dict):
        raise ApiError("Ожидался JSON-объект")
    return data


def _int_param(request: web.Request, name: str, default: int, minimum: int, maximum: int) -> int:
    raw = request.query.get(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _parse_tracks(raw: Any) -> list[Track]:
    if not isinstance(raw, list):
        raise ApiError("Ожидался список треков")
    if len(raw) > 5000:
        raise ApiError("Слишком большой список треков")
    tracks: list[Track] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        track = Track.from_json(item)
        if track.id:
            tracks.append(track)
    if not tracks:
        raise ApiError("Список треков пуст")
    return tracks


def _placeholder_svg(size: int = 500) -> bytes:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 500 500">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#302a22"/><stop offset="1" stop-color="#161410"/>
</linearGradient></defs>
<rect width="500" height="500" fill="url(#g)"/>
<circle cx="250" cy="250" r="167" fill="#171b1c" stroke="#45585d" stroke-width="3"/>
<circle cx="250" cy="250" r="112" fill="none" stroke="#334348" stroke-width="3"/>
<circle cx="250" cy="250" r="55" fill="#345462"/>
<circle cx="250" cy="250" r="17" fill="#a9cad5"/>
</svg>""".encode("utf-8")


def create_app(vega: VegaApp) -> web.Application:
    app = web.Application(client_max_size=8 * 1024 * 1024)

    @web.middleware
    async def security_headers(request: web.Request, handler):
        try:
            response = await handler(request)
        except ApiError as exc:
            response = _error(exc.message, exc.status, hint=exc.hint, code=exc.code)
        except MusicError as exc:
            response = _error(str(exc),409,code="yandex")
        except DavError as exc:
            response = _error(str(exc), 409, code="webdav")
        except NextcloudError as exc:
            response = _error(exc.message, 502, hint=exc.hint, code=str(exc.code))
        except web.HTTPException:
            raise
        except Exception as exc:
            log.error(
                "Unhandled error on %s %s: %s",
                request.method,
                request.path,
                redact(exc),
            )
            response = _error("Внутренняя ошибка Vega", 500)
        if request.path.startswith("/api/") or request.path.startswith("/internal/"):
            response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self'; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        return response

    @web.middleware
    async def auth_middleware(request: web.Request, handler):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.headers.get("X-Vega-Request") != "1":
                return _error("Требуется заголовок X-Vega-Request", 403)
            origin = request.headers.get("Origin")
            if origin:
                try:
                    from urllib.parse import urlsplit

                    if urlsplit(origin).netloc != request.host:
                        return _error("Недопустимый источник запроса", 403)
                except ValueError:
                    return _error("Недопустимый источник запроса", 403)
        if request.path == "/api/controller":
            if not integration.allowed(vega.state.settings, request.headers.get("Authorization", ""),
                                       request.method not in ("GET", "HEAD")):
                return _error("Нет доступа к пульту", 403)
        elif request.path.startswith("/api/") and request.path not in PUBLIC_API:
            if not vega.auth.validate(_session_cookie(request)):
                return _error("Требуется вход", 401, code="auth")
        if (request.method == "POST" and request.path in ("/api/modules","/api/update","/api/preferences")
                and (features.installation() or {}).get("busy")):
            raise ApiError("Дождитесь окончания установки модуля", 409)
        for name, prefixes in module_routes.items():
            if request.path.startswith(prefixes) and not vega.config.enabled(name):
                return _error(f"{features.LABELS[name]} отключён в разделе «Модули»", 409)
        return await handler(request)

    module_routes = {
        "yandex": ("/api/yandex","/internal/yandex/"),
        "nextcloud": ("/api/library/","/api/settings/nextcloud","/internal/stream/"),
        "smb": ("/api/smb/","/api/settings/smb"), "usb": ("/api/usb/",),
        "webdav": ("/api/webdav/","/api/settings/webdav","/internal/webdav/"),
        "bluetooth": ("/api/bluetooth",), "podcast": ("/api/podcasts","/internal/podcast/"),
        "oled": ("/api/diagnostics/oled",),
    }

    app.middlewares.append(security_headers)
    app.middlewares.append(auth_middleware)

    # ------------------------------------------------------------------ auth
    async def auth_status(request: web.Request) -> web.Response:
        return _json(
            {
                "setup": vega.auth.configured,
                "authenticated": vega.auth.validate(_session_cookie(request)),
                "version": __version__,
            }
        )

    async def auth_setup(request: web.Request) -> web.Response:
        if vega.auth.configured:
            return _error("Пароль уже установлен", 409)
        data = await _body(request)
        try:
            token = vega.auth.setup(str(data.get("password") or ""))
        except ValueError as exc:
            return _error(str(exc))
        response = _json({"ok": True, "state": vega.snapshot()})
        _set_session(response, request, token)
        vega.notify()
        return response

    async def auth_login(request: web.Request) -> web.Response:
        if not vega.auth.configured:
            return _error("Сначала задайте пароль", 409, code="setup")
        ip = request.remote or "unknown"
        if not vega.auth.login_allowed(ip):
            return _error("Слишком много попыток. Подождите минуту.", 429)
        data = await _body(request)
        if not vega.auth.check_password(str(data.get("password") or "")):
            vega.auth.note_failure(ip)
            await asyncio.sleep(0.6)
            return _error("Неверный пароль", 401)
        vega.auth.note_success(ip)
        token = vega.auth.create_session()
        response = _json({"ok": True, "state": vega.snapshot()})
        _set_session(response, request, token)
        return response

    async def auth_logout(request: web.Request) -> web.Response:
        vega.auth.revoke(_session_cookie(request))
        response = _json({"ok": True})
        _clear_session(response)
        return response

    async def auth_change_password(request: web.Request) -> web.Response:
        data = await _body(request)
        try:
            vega.auth.change_password(
                str(data.get("current") or ""),
                str(data.get("new") or ""),
            )
        except ValueError as exc:
            return _error(str(exc))
        token = vega.auth.create_session()
        response = _json({"ok": True})
        _set_session(response, request, token)
        return response

    # ------------------------------------------------------------------ state
    async def get_state(request: web.Request) -> web.Response:
        return _json(vega.snapshot())

    async def meters(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                                               "Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        await response.prepare(request)
        queue = vega.meter.subscribe()
        try:
            while True:
                frame = await queue.get()
                if not vega.auth.validate(_session_cookie(request)):
                    break
                await asyncio.wait_for(response.write(
                    f"event: state\ndata: {json.dumps(frame)}\n\n".encode()), 5)
        except (ConnectionError, asyncio.TimeoutError, RuntimeError):
            pass
        finally:
            vega.meter.unsubscribe(queue)
        return response

    async def yandex_library(request: web.Request) -> web.Response:
        if request.method == "GET":
            return _json(vega.yandex_snapshot())
        data = await _body(request)
        action = data.get("action")
        if action in ("wave", "play"):
            return _json(await vega.start_yandex(data))
        if action == "stopWave":
            vega.yandex.station = None
            vega.notify()
            return _json(vega.yandex_snapshot())
        if action == "liked":
            return _json(await vega.yandex.liked_ids())
        if action == "history":
            scope = vega.scope("yandex")
            page = data.get("page", 0)
            if type(page) is not int or not 0 <= page <= 1000:
                raise MusicError("Некорректная страница")
            result = await asyncio.to_thread(vega.collection.page, (scope,), "history", "", page*100)
            return _json({"items":result["items"], "more":result.get("has_more", False)})
        if action == "connect":
            async with vega.ynison.lock:
                await vega.ynison.configure(data.get("enabled"))
                return _json(vega.yandex_snapshot())
        if action == "logout":
            async with vega.ynison.lock:
                await vega.ynison.configure(False)
                async with vega._control_lock:
                    await vega.player.release_source("yandex","Выполнен выход из Яндекс Музыки")
                    result = await vega.yandex.login(action)
        elif action in ("begin","finish"):
            result = await vega.yandex.login(action)
        else:
            return _json(await vega.yandex.browse(data))
        vega.notify()
        response = _json(result)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    async def podcast_library(request: web.Request) -> web.Response:
        key = request.query.get("id", "")
        offset = _int_param(request, "offset", 0, 0, 10000000)
        try:
            if request.method == "POST":
                data = await _body(request)
                key = await vega.podcasts.change(data.get("action"), data)
                vega.notify()
            page = await asyncio.to_thread(vega.podcasts.page, key, offset)
        except ValueError as exc:
            raise ApiError(str(exc)) from exc
        page["revision"] = vega.podcasts.revision
        for track in page.get("tracks", []):
            track["resume"] = vega.player.podcast_position(track["id"])
        return _json(page)

    async def music_command(request: web.Request) -> web.Response:
        return _json(await vega.music_command(await _body(request)))

    async def timer(request: web.Request) -> web.Response:
        vega.set_sleep_timer((await _body(request)).get("minutes"))
        return _json({"sleep_until": int(vega.sleep_until)})

    async def collection(request: web.Request) -> web.Response:
        view = request.query.get("view", "all")
        if view not in ("favorites", "history", "top", "all"):
            return _error("Неизвестный список")
        scopes = tuple(vega.scope(k) for k in ("nextcloud","podcast") if vega.config.enabled(k))
        if vega.config.enabled("smb"):
            scopes += (vega.scope("smb"),)
        if vega.config.enabled("webdav") and vega.webdav.configured:
            scopes += (vega.scope("webdav"),)
        if vega.config.enabled("yandex") and vega.yandex.scope:
            scopes += (vega.yandex.scope,)
        if vega.config.enabled("usb") and vega.usb.configured:
            scopes += (vega.scope("usb"),)
        result = await asyncio.to_thread(vega.collection.page, scopes, view,
                                         request.query.get("q", "")[:200],
                                         _int_param(request, "offset", 0, 0, 10000000))
        return _json(result)

    async def favorite(request: web.Request) -> web.Response:
        data = await _body(request)
        track = _parse_tracks([data.get("track")])[0]
        if track.source == "yandex":
            vega.yandex.resolve(track.id)
        if track.source == "webdav":
            vega.webdav.resolve(track.id)
        if track.source == "usb" and not track.id.startswith(vega.usb.volume.prefix):
            raise ApiError("Трек с другого USB-накопителя", 409)
        await asyncio.to_thread(vega.collection.save, vega.scope(track.source), [track.to_json()], "toggle")
        return _json({"ok": True})

    async def build_index(request: web.Request) -> web.Response:
        vega.index_library(str((await _body(request)).get("source", "")))
        return _json({"ok": True})

    async def get_queue(request: web.Request) -> web.Response:
        return _json(vega.queue_snapshot())

    async def events(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(
            headers={
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            }
        )
        await response.prepare(request)
        queue = vega.subscribe()
        try:
            await response.write(b"retry: 3000\n\n")
            initial = json.dumps(vega.snapshot(), ensure_ascii=False, separators=(",", ":"))
            await response.write(f"event: state\ndata: {initial}\n\n".encode("utf-8"))
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                    if not vega.auth.validate(_session_cookie(request)):
                        break
                    await response.write(f"event: state\ndata: {payload}\n\n".encode("utf-8"))
                except asyncio.TimeoutError:
                    if not vega.auth.validate(_session_cookie(request)):
                        break
                    await response.write(b": heartbeat\n\n")
        except (asyncio.CancelledError, ConnectionResetError, RuntimeError):
            pass
        finally:
            vega.unsubscribe(queue)
        return response

    # ------------------------------------------------------------------ output
    async def get_output(request: web.Request) -> web.Response:
        return _json(vega.devices_snapshot())

    async def output_mode(request: web.Request) -> web.Response:
        data = await _body(request)
        mode = str(data.get("mode") or "")
        uid = data.get("uid")
        return _json(await vega.set_output_mode(mode, str(uid) if uid else None))

    async def output_refresh(request: web.Request) -> web.Response:
        await vega.on_audio_refresh()
        return _json(vega.devices_snapshot())

    async def hifi_preview(request: web.Request) -> web.Response:
        data = await _body(request)
        try:
            return _json(hifi.preview(data))
        except (ValueError, OverflowError) as exc:
            raise ApiError(str(exc)) from exc

    async def hifi_settings(request: web.Request) -> web.Response:
        return _json(await vega.set_hifi(await _body(request)))

    async def repair_output(request: web.Request) -> web.Response:
        return _json(await vega.repair_output())

    async def output_format(request: web.Request) -> web.Response:
        data = await _body(request)
        fmt = str(data.get("format") or "auto")
        try:
            rate = int(data.get("rate", 0))
        except (TypeError, ValueError):
            return _error("Частота должна быть числом")
        return _json(await vega.set_dac_format(fmt, rate))

    async def equalizer_get(request: web.Request) -> web.Response:
        return _json(vega.equalizer_snapshot())

    async def equalizer_set(request: web.Request) -> web.Response:
        data = await _body(request)
        return _json(await vega.set_equalizer(data.get("gains")))

    async def output_test(request: web.Request) -> web.Response:
        data = await _body(request)
        channel = str(data.get("channel") or "")
        if channel not in ("left", "right"):
            return _error("Канал должен быть left или right")
        return _json(await vega.channel_test(channel))

    async def set_volume(request: web.Request) -> web.Response:
        data = await _body(request)
        volume = data.get("volume")
        muted = data.get("muted")
        if volume is not None:
            try:
                volume = int(volume)
            except (TypeError, ValueError):
                return _error("Громкость должна быть числом")
        await vega.set_volume(volume, bool(muted) if muted is not None else None)
        return _json(vega.snapshot()["volume"])

    # ------------------------------------------------------------------ player
    async def player_play(request: web.Request) -> web.Response:
        return _json(await vega.player_play())

    async def player_pause(request: web.Request) -> web.Response:
        return _json(await vega.player_pause())

    async def player_toggle(request: web.Request) -> web.Response:
        return _json(await vega.player_toggle())

    async def player_next(request: web.Request) -> web.Response:
        return _json(await vega.player_next())

    async def player_previous(request: web.Request) -> web.Response:
        return _json(await vega.player_previous())

    async def player_lyrics(request: web.Request) -> web.Response:
        return _json(await vega.player_lyrics())

    async def player_seek(request: web.Request) -> web.Response:
        data = await _body(request)
        try:
            position = float(data.get("position", 0))
        except (TypeError, ValueError):
            return _error("Позиция должна быть числом")
        if "expected" in data:
            if not isinstance(data["expected"], dict):
                return _error("Укажите трек")
            return _json(await vega.player_seek(max(0.0, position), expected=data["expected"]))
        return _json(await vega.player_seek(max(0.0, position)))

    async def player_repeat(request: web.Request) -> web.Response:
        data = await _body(request)
        await vega.player.set_repeat(str(data.get("mode") or "off"))
        vega.notify()
        return _json(vega.player.snapshot())

    async def player_shuffle(request: web.Request) -> web.Response:
        data = await _body(request)
        await vega.player.set_shuffle(bool(data.get("enabled")))
        vega.notify()
        return _json(vega.player.snapshot())

    async def player_resume(request: web.Request) -> web.Response:
        return _json(await vega.resume_nextcloud())

    async def source_mode(request: web.Request) -> web.Response:
        data = await _body(request)
        return _json(await vega.set_source_mode(str(data.get("mode") or "")))

    # ------------------------------------------------------------------ queue
    async def queue_play(request: web.Request) -> web.Response:
        data = await _body(request)
        tracks = _parse_tracks(data.get("tracks"))
        try:
            index = int(data.get("index", 0))
        except (TypeError, ValueError):
            index = 0
        index = max(0, min(len(tracks) - 1, index))
        return _json(await vega.play_tracks(tracks, index))

    async def queue_add(request: web.Request) -> web.Response:
        data = await _body(request)
        tracks = _parse_tracks(data.get("tracks"))
        mode = str(data.get("mode") or "append")
        if mode not in ("append", "next"):
            return _error("Режим должен быть append или next")
        return _json(await vega.queue_add(tracks, mode))

    async def queue_remove(request: web.Request) -> web.Response:
        data = await _body(request)
        try:
            index = int(data.get("index"))
        except (TypeError, ValueError):
            return _error("Неверный индекс")
        await vega.player.remove(index)
        vega.notify()
        return _json(vega.queue_snapshot())

    async def queue_move(request: web.Request) -> web.Response:
        data = await _body(request)
        try:
            src = int(data.get("from"))
            dst = int(data.get("to"))
        except (TypeError, ValueError):
            return _error("Неверные индексы")
        await vega.player.move(src, dst)
        vega.notify()
        return _json(vega.queue_snapshot())

    async def queue_clear(request: web.Request) -> web.Response:
        async with vega._control_lock:
            await vega.player.clear()
            vega.arbiter.clear_interruption()
            await vega._source_tick_locked(force=True)
        vega.notify()
        return _json(vega.queue_snapshot())

    async def queue_play_index(request: web.Request) -> web.Response:
        data = await _body(request)
        try:
            index = int(data.get("index"))
        except (TypeError, ValueError):
            return _error("Неверный индекс")
        async with vega._control_lock:
            if not 0 <= index < len(vega.player.queue):
                return _error("Неверный индекс")
            async with vega._library_transition(vega.player.queue[index]):
                await vega._prepare_user_playback()
                ok = await vega.player.play_index(index, autoplay=True)
                if not ok:
                    raise ApiError("Не удалось включить трек", 500)
                await vega._source_tick_locked(force=True)
        vega.notify()
        return _json(vega.player.snapshot())

    # ------------------------------------------------------------------ bluetooth
    async def bt_get(request: web.Request) -> web.Response:
        return _json(vega.bluetooth_snapshot())

    async def bt_pairing(request: web.Request) -> web.Response:
        data = await _body(request)
        try:
            seconds = int(data.get("seconds", 120))
        except (TypeError, ValueError):
            seconds = 120
        return _json(await vega.bluetooth_start_pairing(seconds))

    async def bt_action(request: web.Request) -> web.Response:
        data = await _body(request)
        action = str(data.get("action") or "")
        address = str(data.get("address") or "")
        return _json(await vega.bluetooth_action(action, address))

    async def bt_codec(request: web.Request) -> web.Response:
        data = await _body(request)
        return _json(await vega.set_bluetooth_codec(str(data.get("codec", ""))))

    # ------------------------------------------------------------------ settings
    async def settings_get(request: web.Request) -> web.Response:
        return _json(vega.settings_snapshot())

    async def settings_nextcloud(request: web.Request) -> web.Response:
        data = await _body(request)
        url = str(data.get("url") or "")
        key = str(data.get("api_key") or "")
        username = str(data.get("username") or "")
        if not key:
            current = vega.state.settings.get("nextcloud", {})
            if str(data.get("keep_key")) == "1":
                key = str(current.get("api_key") or "")
        if not key:
            return _error("Укажите API-ключ Music")
        return _json(await vega.update_nextcloud(url, key, username))

    async def usb_browse(request: web.Request) -> web.Response:
        path = request.query.get("path", "")
        if len(path) > 1000:
            return _error("Слишком длинный путь")
        return _json(await vega.usb_browse(path))

    async def usb_tracks(request: web.Request) -> web.Response:
        offset = _int_param(request, "offset", 0, 0, 10_000_000)
        limit = _int_param(request, "limit", 100, 1, 200)
        return _json(await vega.usb_tracks(offset, limit))

    async def dav_browse(request: web.Request) -> web.Response:
        try:
            return _json(await vega.webdav.browse(request.query.get("path", "")))
        finally:
            vega.notify()

    async def dav_tracks(request: web.Request) -> web.Response:
        offset = _int_param(request, "offset", 0, 0, 10000000)
        limit = _int_param(request, "limit", 100, 1, 200)
        library = vega.webdav
        status = library.status
        try:
            return _json(await library.catalog.tracks(offset, limit))
        finally:
            if library.status != status:
                vega.notify()

    async def dav_settings(request: web.Request) -> web.Response:
        data = await _body(request)
        return _json(await vega.update_webdav(data, clear=request.path.endswith("/clear")))

    async def smb_status(request: web.Request) -> web.Response:
        return _json(vega.smb.public_settings())

    async def smb_browse(request: web.Request) -> web.Response:
        path = str(request.query.get("path") or "")
        if len(path) > 1000:
            return _error("Слишком длинный путь")
        return _json(await vega.smb_browse(path))

    async def smb_tracks(request: web.Request) -> web.Response:
        offset = _int_param(request, "offset", 0, 0, 10_000_000)
        limit = _int_param(request, "limit", 100, 1, 200)
        return _json(await vega.smb_tracks(offset, limit))

    async def smb_reconnect(request: web.Request) -> web.Response:
        return _json(await vega.reconnect_smb())

    async def settings_smb(request: web.Request) -> web.Response:
        data = await _body(request)
        return _json(
            await vega.update_smb(
                str(data.get("url") or ""),
                str(data.get("username") or ""),
                str(data.get("password") or ""),
                str(data.get("domain") or ""),
                str(data.get("version") or ""),
            )
        )

    async def settings_smb_clear(request: web.Request) -> web.Response:
        return _json(await vega.clear_smb())

    async def settings_nextcloud_test(request: web.Request) -> web.Response:
        data = await _body(request)
        url = str(data.get("url") or "")
        key = str(data.get("api_key") or "")
        if not key:
            current = vega.state.settings.get("nextcloud", {})
            key = str(current.get("api_key") or "")
        return _json(await vega.test_nextcloud(url, key, str(data.get("username") or "")))

    async def settings_playback(request: web.Request) -> web.Response:
        data = await _body(request)
        limit = data.get("max_volume", vega.state.settings["max_volume"])
        if type(limit) is not int or not 1 <= limit <= 100:
            return _error("Предел громкости от 1 до 100")
        if "bt_recovery" in data and type(data["bt_recovery"]) is not bool:
            return _error("Некорректная настройка Bluetooth")
        if "bt_startup" in data and data["bt_startup"] != "" and not any(
                d.get("trusted") and d.get("paired") and d.get("address") == data["bt_startup"]
                for d in vega.bluetooth.devices):
            return _error("Выберите доверенное устройство")
        if "replaygain" in data:
            mode = str(data.get("replaygain") or "off")
            if mode not in ("off", "track", "album"):
                return _error("ReplayGain: off, track или album")
            vega.state.settings["replaygain"] = mode
            if hasattr(vega.player, "refresh_replaygain"):
                await vega.player.refresh_replaygain()
        for name in ("bt_recovery", "bt_startup", "max_volume"):
            if name in data:
                vega.state.settings[name] = data[name]
        if vega.state.settings["volume"] > limit:
            await vega.set_volume(limit)
        if "auto_resume_nextcloud" in data:
            vega.state.settings["auto_resume_nextcloud"] = bool(data.get("auto_resume_nextcloud"))
        vega.state.touch()
        vega.notify()
        return _json(vega.settings_snapshot())

    async def oled_test(request: web.Request) -> web.Response:
        if not vega.display or not vega.display.align():
            raise ApiError("Дисплей недоступен. Проверьте подключение и повторите диагностику.", 409)
        return _json({"seconds": 20})

    async def signal_check(request: web.Request) -> web.Response:
        return _json(await vega.check_signal())

    async def diagnostics(request: web.Request) -> web.Response:
        return _json(vega.diagnostics())

    # ------------------------------------------------------------------ library
    async def library_tracks(request: web.Request) -> web.Response:
        offset = _int_param(request, "offset", 0, 0, 10_000_000)
        limit = _int_param(request, "limit", 100, 1, 200)
        return _json(await vega.library_tracks(offset, limit))

    async def library_albums(request: web.Request) -> web.Response:
        offset = _int_param(request, "offset", 0, 0, 10_000_000)
        limit = _int_param(request, "limit", 60, 1, 200)
        return _json(await vega.library_albums(offset, limit))

    async def library_artists(request: web.Request) -> web.Response:
        offset = _int_param(request, "offset", 0, 0, 10_000_000)
        limit = _int_param(request, "limit", 100, 1, 200)
        return _json(await vega.library_artists(offset, limit))

    async def library_artist(request: web.Request) -> web.Response:
        return _json(await vega.library_artist(request.match_info["artist_id"]))

    async def library_album(request: web.Request) -> web.Response:
        return _json(await vega.library_album(request.match_info["album_id"]))

    async def library_playlists(request: web.Request) -> web.Response:
        return _json(await vega.library_playlists())

    async def library_playlist(request: web.Request) -> web.Response:
        return _json(await vega.library_playlist(request.match_info["playlist_id"]))

    async def library_search(request: web.Request) -> web.Response:
        query = str(request.query.get("q") or "").strip()
        if len(query) > 200:
            return _error("Слишком длинный запрос")
        return _json(await vega.library_search(query))

    async def cover(request: web.Request) -> web.Response:
        cover_id = request.match_info["cover_id"]
        size = _int_param(request, "size", 500, 64, 1200)
        cache_control = "private, no-cache"
        try:
            data, content_type = await vega.cover(cover_id, size)
        except ApiError:
            data = _placeholder_svg(size)
            content_type = "image/svg+xml"
            cache_control = "private, max-age=60"
        if cover_id.startswith(("smb-art-", "usb-art-", "podcast-art-", "dav-art-")):
            cache_control = "private, max-age=60"
        if cover_id.startswith("ym-art-"):
            cache_control = "private, max-age=900" if content_type == "image/jpeg" else "private, no-store"
        if cover_id.startswith("bt-art-"):
            cache_control = "private, no-store"
        return web.Response(
            body=data,
            content_type=content_type.split(";")[0],
            headers={"Cache-Control": cache_control},
        )

    # ------------------------------------------------------------------ internal stream
    async def media_stream(request: web.Request) -> web.StreamResponse:
        if request.remote not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return _error("Доступ только с локального адреса", 403)
        token = request.match_info["token"]
        byte_range = request.headers.get("Range", "")
        dav = request.path.startswith("/internal/webdav/")
        variant = None
        if request.path.startswith("/internal/yandex/"):
            if token not in vega.yandex.streams:
                return _error("Поток недоступен",404)
            variant = await vega.yandex.stream(token)
            stream = podcasts.remote(variant.url, byte_range)
            content_type = {"flac":"audio/flac", "flac-mp4":"audio/mp4", "mp3":"audio/mpeg"}[variant.codec]
        elif dav:
            path = vega.webdav.streams.get(token)
            if not path:
                return _error("Поток недоступен", 404)
            stream = vega.webdav.stream(path, byte_range)
            content_type = CONTENT_TYPES.get(Path(path).suffix.lower(), "application/octet-stream")
        else:
            target = vega.podcasts.streams.get(token)
            if not target:
                return _error("Поток недоступен", 404)
            url, suffix = target
            stream = podcasts.remote(url, byte_range)
            content_type = next(k for k, v in podcasts.AUDIO.items() if v == suffix)
        response = None
        try:
            async with stream as remote:
                if (not dav and remote.content_type not in (*podcasts.AUDIO, "application/octet-stream")
                        and not (variant and variant.codec == "flac-mp4" and remote.content_type == "video/mp4")):
                    return _error("Ожидался аудиофайл", 502)
                headers = {k: remote.headers[k] for k in ("Content-Length", "Content-Range", "Accept-Ranges")
                           if k in remote.headers}
                headers["Content-Type"] = content_type
                decoder = variant.decoder(remote.status, headers.get("Content-Range", "")) if variant else None
                prefix = b""
                if remote.status == 200 or headers.get("Content-Range", "").startswith("bytes 0-"):
                    prefix = await remote.content.readexactly(12)
                    if decoder:
                        prefix = decoder.update(prefix)
                    if not podcasts.audio_prefix(prefix) and not (dav and prefix.startswith(
                            (b"RIFF", b"RF64", b"FORM", b"wvpk", b"DSD ", b"FRM8", b"MAC "))):
                        return _error("Вместо аудиофайла получены другие данные", 502)
                response = web.StreamResponse(status=remote.status, headers=headers)
                await response.prepare(request)
                if request.method != "HEAD":
                    await response.write(prefix)
                    async for part in remote.content.iter_chunked(65536):
                        await response.write(decoder.update(part) if decoder else part)
                    if decoder:
                        await response.write(decoder.finalize())
                await response.write_eof()
                return response
        except (ClientError, OSError, EOFError, ValueError, RuntimeError):
            if response is None or not response.prepared:
                return _error("Не удалось открыть аудиопоток", 502)
            response.force_close()
            if request.transport:
                request.transport.close()
            return response

    async def internal_stream(request: web.Request) -> web.StreamResponse:
        peer = request.remote or ""
        if peer not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return _error("Доступ только с локального адреса", 403)
        if not vega.nextcloud:
            return _error("Nextcloud не настроен", 503)
        token = request.match_info["token"]
        try:
            client = vega.nextcloud
            track_id = client.parse_stream_token(token)
            remote = await client.open_stream(
                track_id, request.headers.get("Range")
            )
        except NextcloudError as exc:
            return _error(exc.message, 502, hint=exc.hint)
        headers = {}
        for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "ETag"):
            value = remote.headers.get(name)
            if value:
                headers[name] = value
        headers.setdefault("Accept-Ranges", "bytes")
        headers["Cache-Control"] = "no-store"
        response = web.StreamResponse(status=remote.status, headers=headers)
        starts_at_zero = remote.status == 200 or headers.get("Content-Range", "").startswith("bytes 0-")
        prefix = bytearray() if starts_at_zero else None
        try:
            await response.prepare(request)
            async for chunk in chunks(client, track_id, remote):
                if prefix is not None:
                    prefix.extend(chunk[: FLAC_STREAMINFO_PREFIX_SIZE - len(prefix)])
                    if len(prefix) == FLAC_STREAMINFO_PREFIX_SIZE:
                        info = flac_stream_info(prefix)
                        if info is not None:
                            vega.player.report_stream_audio_info(token, *info)
                        prefix = None
                await response.write(chunk)
            await response.write_eof()
        except (ConnectionError, RuntimeError):
            # A partial response must not be interpreted as a complete file.
            response.force_close()
            if request.transport:
                request.transport.close()
        finally:
            remote.release()
        return response

    # ------------------------------------------------------------------ static
    async def index(request: web.Request) -> web.StreamResponse:
        return web.FileResponse(Path(vega.config.web_dir) / "index.html")

    static_assets = (
        "app.js", "styles.css", "manifest.webmanifest", "sw.js",
        "icon.svg", "icon-192.png", "icon-512.png", "favicon.ico",
        "fonts/arimo-400.ttf", "fonts/arimo-700.ttf", "fonts/gelasio-700.ttf",
        "fonts/arimo-OFL.txt", "fonts/gelasio-OFL.txt",
    )

    async def static_file(request: web.Request) -> web.StreamResponse:
        name = request.path.lstrip("/")
        if name not in static_assets:
            raise web.HTTPNotFound()
        path = Path(vega.config.web_dir) / name
        if not path.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def spa_fallback(request: web.Request) -> web.StreamResponse:
        if request.path.startswith(("/api/", "/internal/", "/fonts/")):
            raise web.HTTPNotFound()
        return web.FileResponse(Path(vega.config.web_dir) / "index.html")

    # ------------------------------------------------------------------ routes
    async def health(request: web.Request) -> web.Response:
        if request.query.get("ready") == "1":
            return _json({"version": __version__, "ready": vega.ready})
        return _json({"ok": True, "version": __version__})

    update_lock = asyncio.Lock()

    def require_idle():
        job = upgrade.status()["job"] or {}
        if (update_lock.locked() or (features.installation() or {}).get("busy") or
                (job.get("stage") in ("pending","download","verify","packages","trial","rollback-running") and (job.get("system") or time.time()-job["time"] < 300))):
            raise ApiError("Дождитесь завершения текущей операции", 409)
        if vega.player.playing or vega.inputs.kind or vega._bt_streaming or vega._testing:
            raise ApiError("Остановите воспроизведение перед изменением системы",409)
        if vega._index_task and not vega._index_task.done():
            raise ApiError("Дождитесь окончания индексации",409)

    def confirm_password(request, data):
        ip = request.remote or "unknown"
        if not vega.auth.login_allowed(ip):
            raise ApiError("Подождите минуту",429)
        if not vega.auth.check_password(str(data.get("password") or "")):
            vega.auth.note_failure(ip)
            raise ApiError("Подтвердите пароль Vega",403)
        vega.auth.note_success(ip)

    async def module_settings(request: web.Request) -> web.Response:
        if request.method == "GET":
            return _json(features.catalogue(vega))
        data = await _body(request)
        action = data.get("action")
        if action not in ("modules","reboot","poweroff","restart","plan","install"):
            raise ApiError("Неизвестная команда")
        if action in ("plan","install"):
            module = data.get("module")
            if not isinstance(module,str) or not features.installable(module,vega.config):
                raise ApiError("Модуль недоступен для установки. Проверьте список модулей.",409)
            if action == "plan":
                try:
                    result = await features.control({"action":"plan","module":module})
                except ValueError as exc:
                    raise ApiError(str(exc),409) from exc
                return _json({**result,"note":features.install_note(module)})
            if not isinstance(data.get("ticket"),str) or not re.fullmatch("[0-9a-f]{64}",data["ticket"]):
                raise ApiError("Сначала откройте план установки",409)
        require_idle()
        if action in ("reboot","poweroff","install"):
            confirm_password(request,data)
        payload = {"action":action}
        if action == "install":
            payload.update(module=module,ticket=data["ticket"])
        if action == "modules":
            changes = data.get("changes")
            if (not isinstance(changes,dict) or not changes or
                    any(k not in features.LABELS or not vega.config.installed(k) or type(v) is not bool
                        for k,v in changes.items())):
                raise ApiError("Модуль недоступен. Проверьте состав установки",409)
            payload.update(changes=changes,previous=data.get("previous",[]))
        await vega.state.flush()
        if vega.state.unsaved:
            raise ApiError("Не удалось сохранить состояние и очередь. Проверьте накопитель.", 503)
        try:
            if action == "install":
                require_idle()
                async with update_lock:
                    return _json(await features.control(payload),202)
            return _json(await features.control(payload))
        except ValueError as exc:
            raise ApiError(str(exc),409) from exc

    async def preferences(request: web.Request) -> web.Response:
        try:
            if request.method == "GET":
                return _json({"schema":"vega-audio-1","settings":features.preferences(vega,vega.state.settings)})
            require_idle()
            data = await _body(request)
            if data.get("schema")!="vega-audio-1":
                raise ValueError("Файл настроек Vega не распознан")
            safe = features.preferences(vega,data.get("settings"))
            if not features.SOCKET.is_socket():
                raise ValueError("Нет службы управления. Выполните полную установку")
            previous = features.preferences(vega,vega.state.settings)
            upgrade.atomic_write(vega.state.dir/"sound-before-restore.json",
                                 json.dumps({"schema":"vega-audio-1","settings":previous}))
            vega.state.settings.update(safe)
            vega.state.touch()
            await vega.state.flush()
            try:
                if vega.state.unsaved:
                    raise ValueError("Не удалось сохранить настройки. Проверьте накопитель.")
                return _json(await features.control({"action":"restart"}))
            except ValueError:
                vega.state.settings.update(previous)
                vega.state.touch()
                await vega.state.flush()
                raise
        except (ValueError,TypeError) as exc:
            raise ApiError(str(exc), 400) from exc

    app.router.add_get("/api/modules", module_settings)
    app.router.add_post("/api/modules", module_settings)
    app.router.add_get("/api/preferences", preferences)
    app.router.add_post("/api/preferences", preferences)
    remote_apk = Path(__file__).with_name("remote.apk")

    async def android_remote(request: web.Request) -> web.Response:
        if not remote_apk.is_file():
            raise ApiError("В этой сборке нет подписанного пульта",404)
        if request.path.endswith(".apk"):
            return web.FileResponse(remote_apk,headers={
                "Content-Type":"application/vnd.android.package-archive",
                "Content-Disposition":'attachment; filename="vega-109-android.apk"',
                "Cache-Control":"private, no-store"})
        digest = await asyncio.to_thread(lambda: hashlib.sha256(remote_apk.read_bytes()).hexdigest())
        return _json({"version":__version__,"sha256":digest})

    app.router.add_get("/api/android",android_remote)
    app.router.add_get("/api/android/vega-109-android.apk",android_remote)

    async def apply_upgrade(request: web.Request) -> web.Response:
        if request.method == "GET":
            return _json({**upgrade.status(),"android":remote_apk.is_file()})
        data = await _body(request)
        action = data.get("action", "local")
        if action == "check":
            try:
                return _json(await asyncio.to_thread(upgrade.releases, data.get("testing") is True))
            except (OSError, ValueError, TypeError):
                raise ApiError("Не удалось проверить выпуски на GitHub. Проверьте сеть и повторите позже.", 502)
        if action not in ("install", "local", "system", "rollback"):
            raise ApiError("Неизвестная команда обновления")
        if update_lock.locked():
            raise ApiError("Обновление уже запускается", 409)
        target = ""
        if action in ("install","system","rollback"):
            target = data.get("version")
            if not isinstance(target, str) or not re.fullmatch(r"1\.\d{1,5}\.\d{1,5}(?:-rc\d{1,6})?",target):
                raise ApiError("Неверная версия")
            if action == "rollback":
                if target != upgrade.status()["rollback"]:
                    raise ApiError("Копия для отката недоступна",409)
            elif upgrade.version(target) <= upgrade.version(__version__):
                raise ApiError("Эта версия уже установлена или устарела", 409)
            if action in ("system","rollback"):
                if not upgrade.OTA_KEY.is_file():
                    raise ApiError("Сначала установите подписанную версию Vega с ключом OTA",409)
                confirm_password(request,data)
            elif not upgrade.KEY.is_file():
                raise ApiError("Установите доверенный ключ /etc/vega-update.pub", 409)
        elif not upgrade.provisioned():
            raise ApiError("На плате нет пакета, подписи или доверенного ключа", 409)
        require_idle()
        async with update_lock:
            job = upgrade.status()["job"] or {}
            if job.get("stage") in ("pending","download","verify","packages","trial","rollback-running") and (job.get("system") or time.time()-job["time"] < 300):
                raise ApiError("Обновление уже выполняется", 409)
            if action in ("system","rollback"):
                await vega.state.flush()
                if vega.state.unsaved:
                    raise ApiError("Не удалось сохранить состояние и очередь",503)
                try:
                    return _json(await features.control({"action":"rollback" if action=="rollback" else "ota","version":target}),202)
                except ValueError as exc:
                    raise ApiError(str(exc),409) from exc
            upgrade.atomic_write(upgrade.STATE/"update-request", target)
            upgrade.progress("pending", target)
            process = await asyncio.create_subprocess_exec(
                "systemctl", "--user", "start", "--no-block", "vega-update.service")
            if await process.wait():
                upgrade.progress("failed", target)
                raise ApiError("Не удалось запустить обновление", 503)
        return _json({"started": True}, 202)

    app.router.add_get("/api/update", apply_upgrade)
    app.router.add_post("/api/update", apply_upgrade)

    async def controller(request: web.Request) -> web.Response:
        if request.method == "POST":
            await integration.command(vega, await _body(request))
        snapshot = vega.snapshot()
        if request.method in ("GET", "HEAD") and "art" in request.query:
            # Only the current revision, never an arbitrary ID from a controller.
            cover = integration.current_art(snapshot)
            if not cover or integration.digest(cover) != request.query["art"]:
                raise ApiError("Обложка сменилась", 409)
            data, mime = await vega.cover(cover, 320)
            if integration.current_art(vega.snapshot()) != cover:
                raise ApiError("Обложка сменилась", 409)
            mime = mime.split(";")[0].lower()
            if mime not in ("image/jpeg", "image/png", "image/webp") or len(data) > 4 * 1024**2:
                raise ApiError("Формат обложки не поддерживается", 415)
            return web.Response(body=data, content_type=mime)
        return _json(integration.status(snapshot, route_ready=vega.audio.route_ready))

    async def integrations(request: web.Request) -> web.Response:
        result = integration.configure(vega, await _body(request))
        await vega.state.flush()
        if vega.state._dirty:
            raise ApiError("Не удалось записать настройки на диск", 503)
        return _json(result)

    app.router.add_get("/api/controller", controller)
    app.router.add_post("/api/controller", controller)
    app.router.add_post("/api/settings/integrations", integrations)
    app.router.add_get("/api/health", health)
    app.router.add_get("/api/auth/status", auth_status)
    app.router.add_post("/api/auth/setup", auth_setup)
    app.router.add_post("/api/auth/login", auth_login)
    app.router.add_post("/api/auth/logout", auth_logout)
    app.router.add_post("/api/auth/password", auth_change_password)

    app.router.add_get("/api/state", get_state)
    app.router.add_get("/api/events", events)
    app.router.add_get("/api/meters", meters)
    app.router.add_post("/api/music", music_command)
    app.router.add_get("/api/yandex",yandex_library)
    app.router.add_post("/api/yandex",yandex_library)
    app.router.add_get("/internal/yandex/{token}",media_stream)
    app.router.add_get("/api/podcasts", podcast_library)
    app.router.add_post("/api/podcasts", podcast_library)
    app.router.add_get("/internal/podcast/{token}", media_stream)
    app.router.add_get("/internal/webdav/{token}", media_stream)
    app.router.add_get("/api/webdav/browse", dav_browse)
    app.router.add_get("/api/webdav/tracks", dav_tracks)
    app.router.add_post("/api/settings/webdav", dav_settings)
    app.router.add_post("/api/settings/webdav/clear", dav_settings)
    app.router.add_post("/api/timer", timer)
    app.router.add_get("/api/collection", collection)
    app.router.add_post("/api/collection/favorite", favorite)
    app.router.add_post("/api/collection/index", build_index)
    app.router.add_get("/api/queue", get_queue)

    app.router.add_get("/api/output", get_output)
    app.router.add_post("/api/output/mode", output_mode)
    app.router.add_post("/api/output/hifi", hifi_settings)
    app.router.add_post("/api/output/hifi/preview", hifi_preview)
    app.router.add_post("/api/output/repair", repair_output)
    app.router.add_post("/api/output/refresh", output_refresh)
    app.router.add_post("/api/output/test", output_test)
    app.router.add_post("/api/output/format", output_format)
    app.router.add_get("/api/equalizer", equalizer_get)
    app.router.add_post("/api/equalizer", equalizer_set)
    app.router.add_post("/api/volume", set_volume)

    app.router.add_post("/api/player/play", player_play)
    app.router.add_post("/api/player/pause", player_pause)
    app.router.add_post("/api/player/toggle", player_toggle)
    app.router.add_post("/api/player/next", player_next)
    app.router.add_post("/api/player/previous", player_previous)
    app.router.add_get("/api/player/lyrics", player_lyrics)
    app.router.add_post("/api/player/seek", player_seek)
    app.router.add_post("/api/player/repeat", player_repeat)
    app.router.add_post("/api/player/shuffle", player_shuffle)
    app.router.add_post("/api/player/resume-nextcloud", player_resume)
    app.router.add_post("/api/source/mode", source_mode)

    app.router.add_post("/api/queue/play", queue_play)
    app.router.add_post("/api/queue/add", queue_add)
    app.router.add_post("/api/queue/remove", queue_remove)
    app.router.add_post("/api/queue/move", queue_move)
    app.router.add_post("/api/queue/clear", queue_clear)
    app.router.add_post("/api/queue/play-index", queue_play_index)

    app.router.add_get("/api/bluetooth", bt_get)
    app.router.add_post("/api/bluetooth/pairing", bt_pairing)
    app.router.add_post("/api/bluetooth/action", bt_action)
    app.router.add_post("/api/bluetooth/codec", bt_codec)

    app.router.add_get("/api/settings", settings_get)
    app.router.add_post("/api/settings/nextcloud", settings_nextcloud)
    app.router.add_post("/api/settings/nextcloud/test", settings_nextcloud_test)
    app.router.add_post("/api/settings/smb", settings_smb)
    app.router.add_post("/api/settings/smb/clear", settings_smb_clear)
    app.router.add_post("/api/settings/playback", settings_playback)
    app.router.add_post("/api/diagnostics/signal", signal_check)
    app.router.add_post("/api/diagnostics/oled", oled_test)
    app.router.add_post("/api/diagnostics", diagnostics)
    app.router.add_get("/api/diagnostics", diagnostics)

    app.router.add_get("/api/library/tracks", library_tracks)
    app.router.add_get("/api/library/albums", library_albums)
    app.router.add_get("/api/library/artists", library_artists)
    app.router.add_get("/api/library/artists/{artist_id}", library_artist)
    app.router.add_get("/api/library/albums/{album_id}", library_album)
    app.router.add_get("/api/library/playlists", library_playlists)
    app.router.add_get("/api/library/playlists/{playlist_id}", library_playlist)
    app.router.add_get("/api/library/search", library_search)
    app.router.add_get("/api/cover/{cover_id}", cover)
    app.router.add_get("/api/usb/browse", usb_browse)
    app.router.add_get("/api/usb/tracks", usb_tracks)
    app.router.add_get("/api/smb/status", smb_status)
    app.router.add_get("/api/smb/browse", smb_browse)
    app.router.add_get("/api/smb/tracks", smb_tracks)
    app.router.add_post("/api/smb/reconnect", smb_reconnect)

    app.router.add_get("/internal/stream/{token}", internal_stream)

    app.router.add_get("/", index)
    for filename in static_assets:
        app.router.add_get("/" + filename, static_file)
    app.router.add_get("/{tail:.*}", spa_fallback)
    return app
