from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import ClientTimeout, web
from aiohttp.test_utils import TestClient, TestServer

from vega import __version__
from vega.app import AppConfig, VegaApp
from vega.model import Track
from vega.nextcloud import NextcloudClient
from vega.web import create_app

ROOT = Path(__file__).resolve().parents[2]


def _track(i: int = 1) -> dict:
    return {
        "id": f"track-{i}",
        "title": f"Трек {i}",
        "artist": "Исполнитель",
        "album": "Альбом",
        "album_id": "album-1",
        "cover_art": "album-1",
        "duration": 180,
    }


async def _run(tmp_path: Path):
    config = AppConfig(
        state_dir=str(tmp_path / "state"),
        cache_dir=str(tmp_path / "cache"),
        web_dir=str(ROOT / "frontend"),
        host="127.0.0.1",
        port=8099,
        mpv_socket=str(tmp_path / "mpv.sock"),
    )
    vega = VegaApp(config)
    app = create_app(vega)
    server = TestServer(app)
    client = TestClient(server)
    await client.start_server()
    try:
        response = await client.get("/api/health")
        assert response.status == 200
        assert (await response.json())["version"] == __version__

        response = await client.get("/api/auth/status")
        status = await response.json()
        assert status["setup"] is False

        response = await client.get("/api/state")
        assert response.status == 401
        signal = "/api/diagnostics/signal"
        assert (await client.post(signal, headers={"X-Vega-Request":"1"}, json={})).status == 401
        for endpoint in ("/api/yandex", "/api/modules", "/api/preferences", "/api/update", "/api/meters", "/api/player/lyrics", "/api/collection", "/api/cover/bt-art-test"):
            assert (await client.get(endpoint)).status == 401

        response = await client.post("/api/auth/setup", json={"password": "secret123"})
        assert response.status == 403  # CSRF header is mandatory

        response = await client.post(
            "/api/auth/setup",
            json={"password": "secret123"},
            headers={"X-Vega-Request": "1"},
        )
        assert response.status == 200

        response = await client.get("/api/state")
        snapshot = await response.json()
        assert snapshot["setup"] is True
        assert (await client.post("/api/yandex",json={"action":"wave"})).status == 403
        for action in ("wave","liked","playlists","like"):
            denied = await client.post("/api/yandex",headers={"X-Vega-Request":"1"},json={"action":action})
            assert denied.status == 409
        assert snapshot["output"]["active"] is None
        assert snapshot["signal_details"][-1]=="Подключите USB-ЦАП"
        assert "no_dac" in snapshot["notices"]
        assert "api_key" not in json.dumps(snapshot)
        assert snapshot["bluetooth"]["codec"] is None

        headers = {"X-Vega-Request": "1"}
        # A caller cannot select a sidecar by URL or seek a different playing song.
        song = Track(id="usb:test:current.flac", title="Тест", source="usb")
        original_index = vega.player.index
        vega.player.queue, vega.player.index = [song], 0
        assert (await client.get('/api/player/lyrics')).status == 409
        vega.active_source = "nextcloud"
        original_lyrics = vega.usb.lyrics

        async def sample(track_id):
            assert track_id == song.id
            return [{"ms": 500, "text": "Первая строка"}]

        async def moved(track_id):
            vega.player.queue[0] = Track(id="other", title="Другой")
            return await sample(track_id)

        vega.usb.lyrics = sample
        info = await client.get("/api/player/lyrics?path=unrelated.lrc")
        assert info.status == 200 and (await info.json())["lines"] == await sample(song.id)
        expected = {"source": song.source, "id": song.id}
        seek = await client.post("/api/player/seek", json={"position": .5, "expected": expected}, headers=headers)
        assert seek.status == 200 and vega.player.position == .5
        vega.usb.lyrics = moved
        assert (await client.get("/api/player/lyrics")).status == 409
        seek = await client.post("/api/player/seek", json={"position": 8, "expected": expected}, headers=headers)
        assert seek.status == 409 and vega.player.position == .5
        vega.usb.lyrics = original_lyrics
        vega.active_source = "none"
        vega.player.queue, vega.player.index, vega.player.position = [], original_index, 0
        config_path = "/api/settings/integrations"
        controller = "/api/controller"
        assert (await client.get(controller)).status == 403
        assert (await client.post(config_path, json={"scope":"read"})).status == 403
        for scope in ("read", "control", "off"):
            result = await client.post(config_path, json={"scope":scope}, headers=headers)
            assert result.status == 200
            assert result.headers["Cache-Control"] == "no-store"
            if scope != "read":
                assert (await client.get(controller, headers=auth)).status == 403
            if scope == "off":
                break
            token = (await result.json())["token"]
            assert token not in (await (await client.get("/api/state")).text())
            assert token not in json.dumps(vega.state.state)
            auth = {"Authorization": "Bearer " + token}
            assert (await client.get(controller, headers=auth)).status == 200
            assert (await client.post(controller, headers=auth, json={})).status == 403
            auth.update(headers)
            original_index = vega.player.index
            vega.player.queue, vega.player.index = [Track(id="hidden", title="Art", cover_art="bt-art-demo")], 0
            vega.bt_art.cover_id, vega.bt_art.data = "bt-art-demo", b"fixture"
            info = await (await client.get(controller, headers=auth)).json()
            assert "bt-art-demo" not in json.dumps(info) and "hidden" not in json.dumps(info)
            assert not info["amp_request"] and len(info["art"]) == 64
            art = controller + "?art=" + info["art"]
            assert (await client.get(art)).status == 403
            assert (await client.get(controller+"?art=other", headers=auth)).status == 409
            response = await client.get(art, headers=auth)
            assert await response.read() == b"fixture" and response.headers["Cache-Control"] == "no-store"
            vega.player.queue, vega.player.index = [], original_index
            vega.bt_art.cover_id, vega.bt_art.data = "", b""
            assert (await client.get(art, headers=auth)).status == 409
            invalid = await client.post(controller, headers=auth, json={"action": "source", "value": "raw"})
            assert invalid.status == (403 if scope == "read" else 400)
            bad = await client.post(controller, headers=auth, json={"action":"volume", "value":101})
            assert bad.status == (403 if scope == "read" else 400)
        for hours in (6, 0, True, 9):
            result = await client.post(config_path, json={"hours":hours}, headers=headers)
            assert result.status == (200 if hours in (6, 0) else 400)
        assert (await client.get("/sw.js")).status == 200
        for font in ("arimo-400.ttf", "arimo-700.ttf", "gelasio-700.ttf"):
            response = await client.get("/fonts/" + font)
            assert response.status == 200
            assert await response.read() == (ROOT / "frontend/fonts" / font).read_bytes()
        assert (await client.get("/fonts/unknown.ttf")).status == 404
        assert (await client.post("/api/update", headers=headers, json={})).status == 409
        from unittest.mock import AsyncMock, patch
        ota = {"action":"system","version":"1.99.0"}
        with patch("vega.upgrade.OTA_KEY", ROOT / "packaging/ota.sha256"), patch(
                "vega.features.control", AsyncMock(return_value={"ok":True})) as control:
            assert (await client.post("/api/update",json=ota)).status == 403
            assert (await client.post("/api/update",headers=headers,json=ota)).status == 403
            with patch.object(vega.auth,"check_password",return_value=True):
                ota["password"] = "ignored"
                vega._testing = True
                assert (await client.post("/api/update",headers=headers,json=ota)).status == 409
                vega._testing = False
                assert (await client.post("/api/update",headers=headers,json=ota)).status == 202
                control.assert_awaited_once_with({"action":"ota","version":"1.99.0"})
                back = {"action":"rollback","version":"1.0.0-rc19","password":"ignored"}
                assert (await client.post("/api/update",headers=headers,json=back)).status == 409
                with patch("vega.upgrade.status",return_value={"job":None,"rollback":back["version"]}):
                    assert (await client.post("/api/update",headers=headers,json=back)).status == 202
                    control.assert_awaited_with({"action":"rollback","version":"1.0.0-rc19"})
        modules = await (await client.get("/api/modules")).json()
        rows = {r["id"]:r for r in modules["items"]}
        assert rows["nextcloud"]["installed"] and rows["yandex"]["installed"] and "tidal" not in rows
        change = {"action":"modules","previous":modules["disabled"],"changes":{"radio":False}}
        assert (await client.post("/api/modules", json=change)).status == 403
        for changes in ({"radio":1}, {"tidal":True}, {"unknown":True}, {}):
            assert (await client.post("/api/modules", headers=headers, json={**change,"changes":changes})).status == 409
        with patch("vega.features.control", AsyncMock(return_value={"ok":True})) as control:
            assert (await client.post("/api/modules", headers=headers, json=change)).status == 200
            control.assert_awaited_once_with(change)
        with patch("vega.features.installable", return_value=True), patch("vega.features.control",
                AsyncMock(return_value={"ok":True,"packages":["acl"],"ticket":"f"*64})) as control:
            plan = {"action":"plan","module":"oled"}
            install = {"action":"install","module":"oled","ticket":"f"*64}
            assert (await client.post("/api/modules",json=plan)).status == 403
            response = await client.post("/api/modules",headers=headers,json=plan)
            assert (await response.json())["packages"] == ["acl"]
            control.assert_awaited_once_with(plan)
            assert (await client.post("/api/modules",headers=headers,json=install)).status == 403
            control.reset_mock()
            with patch.object(vega.auth,"check_password",return_value=True):
                vega._testing = True
                assert (await client.post("/api/modules",headers=headers,json=install)).status == 409
                vega._testing = False
                request = {**install,"packages":["unexpected"],"password":"ignored"}
                assert (await client.post("/api/modules",headers=headers,json=request)).status == 202
                control.assert_awaited_once_with(install)
        with patch("vega.features.installation",return_value={"busy":True}):
            assert (await client.get("/api/modules")).status == 200
            assert (await client.post("/api/modules",headers=headers,json=change)).status == 409
            assert (await client.post("/api/update",headers=headers,json={})).status == 409
        config.disabled = frozenset({"nextcloud","radio","usb","podcast"})
        for endpoint in ("/api/library/albums","/api/podcasts","/api/usb/tracks"):
            assert (await client.get(endpoint)).status == 409
        assert (await client.post("/api/music", headers=headers, json={"action":"add"})).status == 409
        config.disabled = frozenset()
        copy = await (await client.get("/api/preferences")).json()
        assert copy["schema"] == "vega-audio-1" and "api_key" not in json.dumps(copy)
        assert not {"volume","muted","nextcloud","smb","webdav","queue","auth"} & copy["settings"].keys()
        copy["settings"]["dac_rate"]=123
        assert (await client.post("/api/preferences", headers=headers, json=copy)).status == 400

        preview_url = "/api/output/hifi/preview"
        draft = {"text":"Filter 1: ON PK Fc 200 Hz Gain +4 dB Q 1.4"}
        assert (await client.post(preview_url,json=draft)).status==403
        before = json.dumps(vega.state.settings["hifi"])
        response = await client.post(preview_url,json=draft,headers=headers)
        assert (await response.json())["bands"][0]==[200,1.4,4]
        shelf = {"text":"Filter 1: ON LSC Fc 105 Hz Gain +2 dB Q 0.71"}
        response = await client.post(preview_url,json=shelf,headers=headers)
        assert (await response.json())["filter_types"][0] == "LS"
        assert json.dumps(vega.state.settings["hifi"])==before
        assert (await client.post(preview_url,json={"text":"bad"},headers=headers)).status==400
        codec_url = "/api/bluetooth/codec"
        assert (await client.post(codec_url, json={"codec": "auto"})).status == 403
        assert (await client.post(codec_url, json={"codec": "bad"}, headers=headers)).status == 400
        policy = await client.post(codec_url, json={"codec": "auto"}, headers=headers)
        assert (await policy.json())["codec_policy"] == "auto"
        vega.audio.bluetooth_codec = "aptx_hd"
        vega.bluetooth.devices = [{"connected": True}]
        vega.bluetooth.player = {"position": 65500, "status": "paused", "track": {"duration": 120}}
        vega.bt_art.cover_id, vega.bt_art.data = "bt-art-test", b"image"
        bt = await (await client.get("/api/bluetooth")).json()
        assert bt["avrcp"]["track"]["cover_art"] == "bt-art-test"
        image = await client.get("/api/cover/bt-art-test")
        assert await image.read() == b"image"
        assert image.headers["Cache-Control"] == "private, no-store"
        vega.bt_art.cover_id, vega.bt_art.data = "", b""
        assert (await client.get("/api/cover/bt-art-test")).content_type == "image/svg+xml"
        vega.active_source = "bluetooth"
        assert (await client.get("/api/player/lyrics")).status == 409
        assert (await (await client.get("/api/state")).json())["bluetooth"]["avrcp"]["position"] == 65500
        response = await client.post("/api/player/seek", json={"position": 5}, headers=headers)
        assert response.status == 409
        vega.active_source = "nextcloud"
        vega.bluetooth.player = None
        response = await client.get("/api/bluetooth")
        assert response.status == 200
        assert (await response.json())["codec"] == "aptx_hd"
        vega.bluetooth.devices = []
        response = await client.get("/api/bluetooth")
        assert (await response.json())["codec"] is None

        response = await client.get("/")
        assert response.status == 200
        assert "ВЕГА" in await response.text()
        response = await client.get("/app.js")
        assert response.status == 200

        headers = {"X-Vega-Request": "1"}
        assert (await client.post("/api/music", json={"action": "stop"})).status == 403
        for invalid in ({"action": "settings", "alarm": "25:00", "scrobble": True},
                        {"action": "add", "url": "file:///test.mp3", "name": "local"}):
            assert (await client.post("/api/music", json=invalid, headers=headers)).status == 400
        entry = {"action": "add", "url": "https://music.example.org/live.mp3", "name": "Радио"}
        response = await client.post("/api/music", json=entry, headers=headers)
        music = await response.json()
        assert response.status == 200 and music["stations"][0]["name"] == "Радио"
        assert "music.example.org" not in json.dumps(vega.snapshot())
        remove = {"action": "remove", "id": music["stations"][0]["id"]}
        assert (await client.post("/api/music", json=remove, headers=headers)).status == 200
        for minutes, expected in [(721, 400), (True, 400), (30, 200), (0, 200)]:
            response = await client.post("/api/timer", json={"minutes": minutes}, headers=headers)
            assert response.status == expected
            if expected == 200:
                assert bool((await response.json())["sleep_until"]) == bool(minutes)
        for data in ({"max_volume": 101}, {"bt_startup": "unknown"}, {"bt_recovery": 1}):
            response = await client.post("/api/settings/playback", json=data, headers=headers)
            assert response.status == 400
        for count in (1, 0):
            response = await client.post("/api/collection/favorite", json={"track": _track()}, headers=headers)
            assert response.status == 200
            response = await client.get("/api/collection?view=favorites")
            assert len((await response.json())["items"]) == count

        response = await client.get("/api/queue")
        queue = await response.json()
        assert queue["tracks"] == []

        response = await client.post(
            "/api/queue/add",
            json={"tracks": [_track(1)], "mode": "append"},
            headers={"X-Vega-Request": "1"},
        )
        assert response.status == 200
        response = await client.get("/api/queue")
        queue = await response.json()
        assert len(queue["tracks"]) == 1
        assert queue["tracks"][0]["title"] == "Трек 1"
        stale = {"position": 12, "expected": {"source": "usb", "id": "stale"}}
        assert (await client.post("/api/player/seek", json=stale, headers=headers)).status == 409

        response = await client.post(
            "/api/queue/play-index",
            json={"index": 0},
            headers={"X-Vega-Request": "1"},
        )
        assert response.status == 409

        response = await client.post(
            "/api/output/test",
            json={"channel": "left"},
            headers={"X-Vega-Request": "1"},
        )
        assert response.status == 409

        response = await client.post(
            "/api/equalizer",
            json={"gains": [0, 1, 2, 3, 4, 5, 6, 7]},
            headers={"X-Vega-Request": "1"},
        )
        assert response.status == 200
        equalizer = await response.json()
        assert equalizer["gains"] == [0, 1, 2, 3, 4, 5, 6, 7]

        response = await client.post(
            "/api/output/format",
            json={"format": "S24_3LE", "rate": 96000},
            headers={"X-Vega-Request": "1"},
        )
        assert response.status == 200
        output = await response.json()
        assert output["format"]["requested_format"] == "S24_3LE"
        assert output["format"]["requested_rate"] == 96000

        response = await client.get("/api/settings")
        settings = await response.json()
        assert settings["equalizer_gains"] == [0, 1, 2, 3, 4, 5, 6, 7]
        assert settings["dac_format"] == "S24_3LE"
        assert settings["dac_rate"] == 96000

        response = await client.get("/api/smb/status")
        assert response.status == 200
        assert (await response.json())["configured"] is False
        response = await client.get("/api/smb/browse?path=")
        assert response.status == 409

        response = await client.get("/api/cover/album-1")
        assert response.status == 200
        assert response.headers["Cache-Control"] == "private, max-age=60"
        assert (await response.read()).startswith(b"<svg")

        vega.state.settings["nextcloud"]["api_key"] = "SUPER-SECRET-KEY"
        vega.state.settings["nextcloud"]["url"] = (
            "https://cloud.example/index.php/apps/music/subsonic"
        )
        response = await client.get("/api/settings")
        text = await response.text()
        assert "SUPER-SECRET-KEY" not in text
        settings = json.loads(text)
        assert settings["nextcloud"]["has_key"] is True

        response = await client.get("/api/diagnostics")
        diag_text = await response.text()
        assert "SUPER-SECRET-KEY" not in diag_text
        diag = json.loads(diag_text)
        assert diag["nextcloud"]["has_key"] is True
        assert diag["oled"]=="disabled" and "SSD1306" in " ".join(diag["summary"])
        assert diag["paths"]["state"].endswith("state")
        assert not diag["oled_test"]
        assert snapshot["output"]["signal_check"] is True
        assert (await client.post(signal, json={})).status == 403
        assert (await client.post(signal, headers={"X-Vega-Request":"1"}, json={})).status == 409
        target = "/api/diagnostics/oled"
        assert (await client.post(target,json={})).status == 403
        headers = {"X-Vega-Request":"1"}
        assert (await client.post(target,headers=headers,json={})).status == 409
        from unittest.mock import Mock, patch
        with patch.object(vega, "display", Mock(status="online")) as display:
            response = await client.post(target,headers=headers,json={})
            assert (await response.json()) == {"seconds":20}
            display.align.assert_called_once_with()

        response = await client.post(
            "/api/auth/logout", headers={"X-Vega-Request": "1"}
        )
        assert response.status == 200
        response = await client.get("/api/state")
        assert response.status == 401
    finally:
        await vega.stop()
        await client.close()


def test_http_api_end_to_end(tmp_path):
    asyncio.run(_run(tmp_path))


async def _run_flac_stream_test(tmp_path: Path, monkeypatch):
    sample_rate = 96_000
    bit_depth = 24
    # STREAMINFO packs sample rate, channels minus one, bit depth minus one,
    # and total samples into eight bytes.
    sample_fields = (sample_rate << 44) | (1 << 41) | ((bit_depth - 1) << 36) | 1024
    prefix = (
        b"fLaC\x80\x00\x00\x22"
        + b"\x10\x00\x10\x00"
        + bytes(6)
        + sample_fields.to_bytes(8, "big")
        + bytes(16)
    )
    assert len(prefix) == 42
    # Include a second valid prefix at byte 64. A nonzero range that starts
    # with these bytes must still be ignored by the metadata probe.
    audio = prefix + bytes(22) + prefix + b"example audio payload"
    requests = []
    reports = []
    reported = asyncio.Event()
    ranges = {
        None: (0, len(audio)),
        "bytes=0-63": (0, 64),
        "bytes=0-40": (0, 41),
        "bytes=64-": (64, len(audio)),
    }

    async def stream(request: web.Request) -> web.StreamResponse:
        byte_range = request.headers.get("Range")
        requests.append(byte_range)
        assert request.query["id"] == "flac-track"
        assert request.query["format"] == "raw"
        start, stop = ranges[byte_range]
        payload = audio[start:stop]
        headers = {"Content-Type": "audio/flac", "Content-Length": str(len(payload))}
        if byte_range:
            headers["Content-Range"] = f"bytes {start}-{stop - 1}/{len(audio)}"
        response = web.StreamResponse(status=206 if byte_range else 200, headers=headers)
        await response.prepare(request)
        await response.write(payload[:17])
        await asyncio.sleep(0)
        await response.write(payload[17:42])
        if start == 0 and len(payload) >= len(prefix):
            # The proxy must be able to report using only the 42-byte header
            # while the upstream still has the rest of the response pending.
            await asyncio.wait_for(reported.wait(), timeout=5)
        await response.write(payload[42:])
        return response

    def report(token: str, bit_depth: int, sample_rate: int) -> None:
        reports.append((token, bit_depth, sample_rate))
        reported.set()

    upstream = web.Application()
    base = "/index.php/apps/music/subsonic"
    upstream.router.add_get(base + "/rest/stream", stream)
    vega = VegaApp(AppConfig(
        state_dir=str(tmp_path / "state"),
        cache_dir=str(tmp_path / "cache"),
        web_dir=str(ROOT / "frontend"),
        mpv_socket=str(tmp_path / "mpv.sock"),
    ))
    monkeypatch.setattr(vega.player, "report_stream_audio_info", report)
    async with TestServer(upstream) as music:
        vega.nextcloud = NextcloudClient(
            str(music.make_url(base)), api_key="", cache_dir=tmp_path / "covers",
            secret=vega.state.secret,
        )
        try:
            token = vega.nextcloud.make_stream_token("flac-track")
            async with TestClient(TestServer(create_app(vega)), timeout=ClientTimeout(total=10)) as client:
                for byte_range, (start, stop) in ranges.items():
                    reported.clear()
                    reports.clear()
                    headers = {"Range": byte_range} if byte_range else {}
                    async with client.get(f"/internal/stream/{token}", headers=headers) as response:
                        assert response.status == (206 if byte_range else 200)
                        assert response.headers["Content-Type"] == "audio/flac"
                        assert response.headers["Content-Length"] == str(stop - start)
                        expected_range = f"bytes {start}-{stop - 1}/{len(audio)}" if byte_range else None
                        assert response.headers.get("Content-Range") == expected_range
                        assert await response.read() == audio[start:stop]
                    should_report = start == 0 and stop >= len(prefix)
                    assert reports == ([(token, bit_depth, sample_rate)] if should_report else [])
            assert requests == list(ranges)
        finally:
            await vega.stop()


def test_stream_proxy_reports_flac_streaminfo_without_changing_payload(tmp_path, monkeypatch):
    asyncio.run(_run_flac_stream_test(tmp_path, monkeypatch))


def test_yandex_stream_proxy_validates_decoded_audio_and_range(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager
    import io
    import secrets
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import pytest
    from vega import podcasts, yandex

    pytest.importorskip("cryptography")
    data = b"\x00\x00\x00\x18ftypisom" + secrets.token_bytes(70000)
    variant = yandex.Stream("https://storage.yandex.net/song", "flac-mp4", secrets.token_bytes(16))
    cipher = variant.decoder(200, "")
    encoded = cipher.update(data) + cipher.finalize()

    @asynccontextmanager
    async def upstream(url, byte_range):
        assert url == variant.url
        start = int(byte_range[6:-1]) if byte_range else 0
        remaining = io.BytesIO(encoded[start:])
        async def chunks(size):
            while chunk := remaining.read(size):
                yield chunk
        headers = {"Content-Length": str(len(encoded) - start)}
        if byte_range:
            headers["Content-Range"] = f"bytes {start}-{len(encoded)-1}/{len(encoded)}"
        content = SimpleNamespace(readexactly=AsyncMock(side_effect=remaining.read), iter_chunked=chunks)
        yield SimpleNamespace(content_type="application/octet-stream", headers=headers,
                              status=206 if byte_range else 200, content=content)

    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), str(ROOT / "frontend")))
        ticket = secrets.token_urlsafe(24)
        app.yandex.streams[ticket] = "test"
        app.yandex.stream = AsyncMock(return_value=variant)
        monkeypatch.setattr(podcasts, "remote", upstream)
        async with TestClient(TestServer(create_app(app))) as client:
            for start in (0, 27):
                headers = {"Range": f"bytes={start}-"} if start else {}
                async with client.get("/internal/yandex/" + ticket, headers=headers) as response:
                    assert response.status == (206 if start else 200)
                    assert response.content_type == "audio/mp4"
                    assert await response.read() == data[start:]
            app.yandex.stream.return_value = yandex.Stream(variant.url, variant.codec, secrets.token_bytes(16))
            assert (await client.get("/internal/yandex/" + ticket)).status == 502
        await app.state.close()
    asyncio.run(run())
