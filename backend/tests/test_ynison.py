import asyncio
import json
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from vega.app import AppConfig, VegaApp
from vega.model import UsbDac
from vega.web import create_app
from vega.ynison import NAME, REDIRECT, SERVICE, Receiver, endpoint


def setup_player(tmp_path):
    app = VegaApp(AppConfig(str(tmp_path), str(tmp_path), str(tmp_path)))
    app.ready = True
    app.active_dac = UsbDac("usb", 5, "test", "USB")
    app.audio.route_ready = True
    app.audio.apply_volume = AsyncMock()
    app._source_tick_locked = AsyncMock()
    app.yandex._bind("123", secrets.token_urlsafe(32))
    app.yandex.api = Mock()
    app.yandex.api.tracks.side_effect = lambda ids: [
        SimpleNamespace(id=n, title=n, albums=[], artists=[], duration_ms=180000) for n in reversed(ids)]

    async def load(autoplay, start):
        app.player.playing = autoplay
        return True

    async def pause():
        app.player.playing = False

    app.player._load_current = AsyncMock(side_effect=load)
    app.player.pause = AsyncMock(side_effect=pause)
    link = Receiver(app.ynison, "local")
    link.ws = AsyncMock()
    return app, link


def frame(target="local", index=1, ms=15325, paused=False):
    version = {"device_id": "phone", "version": str(ms)}
    queue = {"playable_list": [{"playable_id": n, "playable_type": "TRACK"}
                               for n in ["10:20", "11", "12", "13"]],
             "current_playable_index": index, "version": version}
    status = {"paused": paused, "progress_ms": str(ms), "duration_ms": "180000", "version": version}
    return {"devices": [{"info": {"device_id": "local"}}], "active_device_id_optional": target,
            "player_state": {"player_queue": queue, "status": status}}


def test_only_selected_player_can_take_over(tmp_path):
    async def run():
        app, link = setup_player(tmp_path)
        p = app.player
        await link.accept(frame("phone"))
        assert link.registered and not p.queue
        assert not app.yandex.api.tracks.called
        await link.accept({"active_device_id_optional": "local"})
        assert app.active_source == "nextcloud" and p.playing
        assert [x.title for x in p.queue] == ["10", "11", "12", "13"]
        assert p.index == 1 and p.position == 15.325 and p.current.source == "yandex"
        p._load_current.assert_awaited_once_with(autoplay=True, start=15.325)
        p.position = 19
        await link.accept(frame())
        assert p.position == 19
        await link.accept({"player_state": {"status": link.status}})
        assert p.position == 19
        await link.accept({"player_state": {"status": frame(ms=34000, paused=True)["player_state"]["status"]}})
        assert not p.playing and p.position == 34
        await link.accept(frame(ms=36000))
        assert p.playing and p.position == 36
        await link.accept({"active_device_id_optional": "phone"})
        assert not p.playing and link.revision is None
        await link.accept(frame("phone", index=3))
        assert p.index == 1 and not p.playing
    asyncio.run(run())


def test_volume_and_local_queue_priority(tmp_path):
    async def run():
        app, link = setup_player(tmp_path)
        app.state.settings.update(max_volume=55, muted=True, volume=23)
        msg = frame()
        info = {"volume": .9, "version": {"device_id": "phone", "version": "2"}}
        msg["devices"][0]["volume_info"] = info
        await link.accept(msg)
        assert app.state.settings["volume"] == 23
        info["version"] = {**info["version"], "version": "3"}
        await link.accept({"devices": msg["devices"]})
        assert app.state.settings["volume"] == 55 and app.state.settings["muted"]
        assert link.ws.send_json.call_args.args[0]["update_volume_info"]["volume_info"]["volume"] == .55
        app.player.index = 2
        await link.publish()
        published = link.ws.send_json.call_args.args[0]["update_player_state"]["player_state"]
        assert published["player_queue"]["current_playable_index"] == 2
        await link.accept({"player_state": published})
        assert app.yandex.api.tracks.call_count == 1
        app.player._persist_queue()
        await link.accept(frame(index=3))
        assert app.player.index == 2 and link.blocked
        await link.accept(frame("phone"))
        app.player.pause.assert_not_awaited()
    asyncio.run(run())


def test_dac_shuffle_and_unavailable_tracks(tmp_path):
    async def run():
        app, link = setup_player(tmp_path)
        app.active_dac = None
        await link.accept(frame())
        assert link.blocked and not app.player.queue
        app.active_dac = SimpleNamespace(uid="usb")
        await link.accept(frame("phone"))
        await link.accept(frame(paused=True))
        assert not app.player.queue
        msg = frame()
        queue = msg["player_state"]["player_queue"]
        queue["shuffle_optional"] = {"playable_indices": [3, 1, 0, 2]}
        queue["playable_list"][0]["playable_type"] = "LOCAL_TRACK"
        await link.accept(msg)
        assert [t.title for t in app.player.queue] == ["13", "11", "12"]
        await link.accept(frame("phone"))
        queue["playable_list"][1]["playable_id"] = "https://invalid.example/1"
        await link.accept(msg)
        assert link.blocked and not app.player.playing
        assert app.yandex.api.tracks.call_count == 1
    asyncio.run(run())


def test_redirect_policy():
    for host in ("bad.example", "music.yandex.ru.example", "ws.music.yandex.ru@bad.example",
                 "ws.music.yandex.ru:80", "ws.music.yandex.ru/path", "ws.music.yandex.ru#fragment"):
        with pytest.raises(ValueError):
            endpoint({"host": host, "redirect_ticket": secrets.token_hex(), "session_id": 1})


def test_socket_and_authenticated_lifecycle(tmp_path, monkeypatch):
    async def run():
        app, _ = setup_player(tmp_path)
        received = []
        ticket = secrets.token_hex()
        ready = asyncio.Event()
        disconnected = asyncio.Event()

        async def handshake(request):
            socket = web.WebSocketResponse(protocols=("Bearer",))
            await socket.prepare(request)
            protocol = request.headers["Sec-WebSocket-Protocol"]
            info = json.loads(protocol.split(", ", 2)[2])
            assert request.headers["Authorization"] == "OAuth " + app.yandex.token
            assert json.loads(info["Ynison-Device-Info"])["type"] == 1
            if request.path == "/redirect":
                await socket.send_json({"host": "ws.music.yandex.ru:443", "session_id": 3,
                                        "redirect_ticket": ticket})
            else:
                assert info["Ynison-Redirect-Ticket"] == ticket and info["Ynison-Session-Id"] == "3"
                received.append(await socket.receive_json())
                device = received[0]["update_full_state"]["device"]
                assert device["info"]["device_id"] == info["Ynison-Device-Id"]
                await socket.send_json({"devices": [device], "active_device_id_optional": "phone"})
                await socket.send_json(frame(device["info"]["device_id"]))
                received.append(await socket.receive_json())
                ready.set()
                await socket.receive()
                disconnected.set()
            return socket

        routes = web.Application()
        routes.router.add_get("/redirect", handshake)
        routes.router.add_get(SERVICE, handshake)
        async with TestServer(routes) as mock, TestClient(TestServer(create_app(app))) as api:
            original = aiohttp.ClientSession.ws_connect

            def connect(client, url, **kwargs):
                assert url in (REDIRECT, "wss://ws.music.yandex.ru:443" + SERVICE)
                return original(client, mock.make_url("/redirect" if url == REDIRECT else SERVICE), **kwargs)

            monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", connect)
            headers = {"X-Vega-Request": "1"}
            url = "/api/yandex"
            request = {"action": "connect", "enabled": True}
            assert (await api.post(url, json=request, headers=headers)).status == 401
            assert (await api.post("/api/auth/setup", json={"password": secrets.token_hex()}, headers=headers)).ok
            assert not (await (await api.get(url)).json())["connect"]["enabled"]
            assert (await api.post(url, json=request)).status == 403
            assert (await api.post(url, json={**request, "enabled": "true"}, headers=headers)).status == 409
            try:
                assert (await api.post(url, json=request, headers=headers)).ok
                await asyncio.wait_for(ready.wait(), 4)
                full = received[0]["update_full_state"]
                assert full["device"]["info"]["title"] == NAME
                assert full["device"]["capabilities"]["can_be_player"] and not full["is_currently_active"]
                assert received[0]["activity_interception_type"] == "DO_NOT_INTERCEPT_BY_DEFAULT"
                assert received[1]["update_playing_status"]["playing_status"]["progress_ms"] == "15325"
                status = await (await api.get(url)).json()
                assert status["connect"]["state"] == "active"
                assert app.yandex.token not in str(status) and ticket not in str(status)
                task = app.ynison.task
                assert (await api.post(url, json=request, headers=headers)).ok
                assert app.ynison.task is task
                assert (await api.post(url, json={"action": "logout"}, headers=headers)).ok
                await asyncio.wait_for(disconnected.wait(), 3)
                assert app.ynison.task is None and not app.state.settings["ynison"]
                assert not app.yandex.scope and not app.player.playing
            finally:
                await app.ynison.stop()
    asyncio.run(run())


def test_long_playlist_and_unversioned_echo(tmp_path):
    async def run():
        app, link = setup_player(tmp_path)
        msg = frame(index=0)
        msg["player_state"]["player_queue"]["playable_list"] = [
            {"playable_id": str(i + 1)} for i in range(500)]
        await link.accept(msg)
        assert len(app.player.queue) == 36
        echo = {k: v for k, v in link.status.items() if k != "version"}
        await link.accept({"player_state": {"status": echo}})
        assert link.ws.send_json.await_count == 1
        for index in range(31, 400, 31):
            app.player.index = link.indices.index(index)
            await link.publish()
            assert link.current_index() == index
            assert len(app.player.queue) == len(link.indices) <= 136
            assert len(set(link.indices)) == len(link.indices)
            assert app.player.current.title == str(index + 1)
        assert all(len(call.args[0]) <= 40 for call in app.yandex.api.tracks.call_args_list)
    asyncio.run(run())


def test_changes_during_catalogue_lookup_win(tmp_path):
    async def run():
        app, link = setup_player(tmp_path)
        original = app.yandex.connect_tracks

        async def change(numbers):
            app.active_source = "radio"
            return await original(numbers)

        app.yandex.connect_tracks = change
        await link.accept(frame())
        assert not app.player.queue and app.active_source == "radio" and link.blocked
    asyncio.run(run())


def test_empty_selection_then_start_and_lost_connection(tmp_path):
    async def run():
        app, link = setup_player(tmp_path)
        msg = frame()
        msg["player_state"]["player_queue"]["playable_list"] = []
        await link.accept(msg)
        assert not link.blocked and not app.player.playing
        await link.accept(frame())
        assert app.player.playing
        await link.accept({"player_state": {"status": {"paused": True, "version": {
            "device_id": "server-paused-on-active-device-disconnecting"}}}})
        assert not app.player.playing and link.revision is None
        await link.accept({"player_state": frame()["player_state"]})
        assert not app.player.playing
    asyncio.run(run())


def test_passive_start_and_retry_is_private(tmp_path, monkeypatch, caplog):
    async def run():
        app, _ = setup_player(tmp_path)
        attempts = []

        async def offline(link, http, token):
            attempts.append(link.device)
            raise ConnectionError(token)

        monkeypatch.setattr(Receiver, "run", offline)
        app.ynison.start()
        assert app.ynison.task is None
        for _ in range(2):
            await app.ynison.configure(True)
            await asyncio.sleep(0)
            state = app.ynison.snapshot()
            assert state["state"] == "retry"
            assert app.yandex.token not in str(state) + caplog.text
            await app.ynison.configure(False)
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        assert not app.player.queue
    asyncio.run(run())
