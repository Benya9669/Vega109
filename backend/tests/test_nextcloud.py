from __future__ import annotations

import asyncio
from pathlib import Path

from aiohttp import web

from vega.nextcloud import NextcloudClient, NextcloudError, normalize_url


def test_url_normalization_handles_nextcloud_subfolder_and_rest():
    assert normalize_url("https://cloud.example/index.php/apps/music/subsonic") == (
        "https://cloud.example/index.php/apps/music/subsonic/rest"
    )
    assert normalize_url("https://cloud.example/nextcloud/index.php/apps/music/subsonic/rest/") == (
        "https://cloud.example/nextcloud/index.php/apps/music/subsonic/rest"
    )
    assert normalize_url("https://cloud.example/apps/music") == (
        "https://cloud.example/apps/music/subsonic/rest"
    )
    assert normalize_url("cloud.example/index.php/apps/music/subsonic/") == (
        "https://cloud.example/index.php/apps/music/subsonic/rest"
    )


def test_url_normalization_rejects_unrelated_path():
    try:
        normalize_url("https://cloud.example/index.php/apps/files")
    except Exception as exc:
        assert "subsonic" in str(exc).lower()
    else:
        raise AssertionError("expected rejection")


def _payload(data: dict, status: str = "ok") -> dict:
    return {"subsonic-response": {"status": status, "version": "1.16.1", **data}}


async def _run_auth_test(tmp_path: Path):
    requests = []

    async def handler(request: web.Request) -> web.Response:
        requests.append(dict(request.query))
        if request.path.endswith("/ping"):
            if request.query.get("apiKey") == "modern-key":
                return web.json_response(_payload({"type": "nextcloud", "serverVersion": "31"}))
            if request.query.get("u") == "alice" and request.query.get("p") == "legacy-key":
                return web.json_response(_payload({"type": "nextcloud", "serverVersion": "31"}))
            if "apiKey" in request.query:
                return web.json_response(
                    _payload(
                        {"error": {"code": 44, "message": "Invalid API key"}},
                        status="failed",
                    )
                )
            return web.json_response(
                _payload({"error": {"code": 10, "message": "User authentication required"}}, status="failed")
            )
        if request.path.endswith("/tokenInfo"):
            return web.json_response(_payload({"tokenInfo": {"username": "alice"}}))
        if request.path.endswith("/search3"):
            return web.json_response(
                _payload(
                    {
                        "searchResult3": {
                            "song": [
                                {
                                    "id": "track-1",
                                    "title": "Track",
                                    "artist": "Artist",
                                    "album": "Album",
                                    "albumId": "album-3",
                                    "duration": 123,
                                    "bitRate": 980,
                                    "bitDepth": 24,
                                    "samplingRate": 96000,
                                    "replayGain": {
                                        "trackGain": -6.5,
                                        "albumGain": -5.0,
                                        "trackPeak": 0.9,
                                        "albumPeak": 0.8,
                                    },
                                }
                            ]
                        }
                    }
                )
            )
        if request.path.endswith("/getSongList"):
            return web.json_response(
                _payload(
                    {
                        "songList": {
                            "song": [
                                {
                                    "id": "track-1",
                                    "title": "Track",
                                    "artist": "Artist",
                                    "album": "Album",
                                    "albumId": "album-3",
                                    "duration": 123,
                                    "replayGain": {
                                        "trackGain": -6.5,
                                        "albumGain": -5.0,
                                        "trackPeak": 0.9,
                                        "albumPeak": 0.8,
                                    },
                                }
                            ]
                        }
                    }
                )
            )
        if request.path.endswith("/getLyricsBySongId"):
            if request.query["id"] == "unsupported":
                return web.Response(status=404)
            return web.json_response(_payload({"lyricsList": {"structuredLyrics": [
                {"synced": False, "line": [{"value": "skip"}]},
                {"synced": True, "offset": 125, "line": [{"start": 2100, "value": "Ветер"}, None]}
            ]}}))
        if request.path.endswith("/scrobble") and request.query.get("id") == "unsupported":
            return web.Response(status=404)
        if request.path.endswith("/getCoverArt"):
            return web.Response(body=b"\xff\xd8\xff\xe0fakejpeg", content_type="image/jpeg")
        return web.json_response(_payload({}))

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}/index.php/apps/music/subsonic"
    try:
        modern = NextcloudClient(
            base,
            "modern-key",
            "",
            cache_dir=tmp_path / "covers-modern",
            secret="secret",
            timeout=5,
        )
        await modern.start()
        info = await modern.ping()
        assert info.auth == "apiKey"
        assert info.username == "alice"
        tracks = await modern.all_tracks(0, 100)
        assert tracks[0].id == "track-1"
        assert await modern.lyrics(tracks[0].id) == [{"ms": 1975, "text": "Ветер"}]
        assert await modern.lyrics("unsupported") == []
        assert modern.status == "online"
        await modern.scrobble(tracks[0].id)
        assert requests[-1]["submission"] == "true" and requests[-1]["id"] == tracks[0].id
        try:
            await modern.scrobble("unsupported")
        except NextcloudError:
            assert modern.status == "online"
        else:
            raise AssertionError("Missing scrobble method must be reported")
        assert tracks[0].to_json()["bit_depth"] == 24
        assert tracks[0].to_json()["sample_rate"] == 96000
        assert tracks[0].bitrate == 980
        assert abs(tracks[0].replay_gain["track_gain"] + 6.5) < 0.01
        before = len(requests)
        covers = await asyncio.gather(*(modern.cover("album-3",100) for _ in range(5)))
        assert len(requests) == before + 1 and len(set(covers)) == 1
        cover, ctype = covers[0]
        assert cover.startswith(b"\xff\xd8\xff")
        assert ctype == "image/jpeg"
        token = modern.make_stream_token("track-1")
        assert modern.parse_stream_token(token) == "track-1"
        assert modern.make_stream_token("track-1") != token
        await modern.close()

        legacy = NextcloudClient(
            base,
            "legacy-key",
            "alice",
            cache_dir=tmp_path / "covers-legacy",
            secret="secret",
            timeout=5,
        )
        await legacy.start()
        info = await legacy.ping()
        assert info.auth == "legacy"
        assert legacy.auth_mode == "legacy"
        await legacy.close()
    finally:
        await runner.cleanup()


def test_modern_api_key_and_legacy_fallback(tmp_path):
    asyncio.run(_run_auth_test(tmp_path))


async def _run_failed_auth(tmp_path: Path):
    async def handler(request: web.Request) -> web.Response:
        return web.json_response(
            _payload({"error": {"code": 44, "message": "Invalid API key"}}, status="failed")
        )

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        client = NextcloudClient(
            f"http://127.0.0.1:{port}/index.php/apps/music/subsonic",
            "bad",
            "",
            cache_dir=tmp_path,
            secret="secret",
            timeout=5,
        )
        await client.start()
        try:
            await client.ping()
        except Exception as exc:
            assert "ключ" in str(exc).lower()
        else:
            raise AssertionError("expected failure")
        await client.close()
    finally:
        await runner.cleanup()


def test_invalid_key_is_reported(tmp_path):
    asyncio.run(_run_failed_auth(tmp_path))
