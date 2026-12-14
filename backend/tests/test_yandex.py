import asyncio
import json
import secrets
from types import SimpleNamespace as Record
from unittest.mock import Mock

import pytest

from vega import yandex as ym


def test_device_flow_and_logout(tmp_path, monkeypatch):
    async def run():
        path = tmp_path / "yandex.json"
        secret, token, device = (secrets.token_urlsafe(32) for _ in range(3))
        music = ym.YandexMusic(path, secret)
        api = Mock(account_uid=81)
        api.init.return_value = api
        api.request_device_code.return_value = Record(
            verification_url="https://ya.ru/device", user_code="12345678",
            device_code=device, interval=5, expires_in=600)
        api.poll_device_token.side_effect = [None, Record(access_token=token)]
        monkeypatch.setattr(ym, "client", lambda *args: api)
        challenge = await music.login("begin")
        assert challenge["code"] == "12345678" and device not in json.dumps(challenge)
        assert await music.login("finish") == challenge
        api.poll_device_token.assert_not_called()
        music.next_poll = 0
        assert await music.login("finish") == challenge
        music.next_poll = 0
        assert await music.login("finish") == {"configured": True, "error": ""}
        restored = ym.YandexMusic(path, secret)
        assert restored.token == token and restored.scope == music.scope
        key = "ym-" + music.scope[:20] + "-43"
        link = music.stream_path(key)
        assert token not in link and token not in json.dumps(music.status())
        assert restored.resolve(key) == "43"
        await music.login("logout")
        assert not music.streams and not ym.YandexMusic(path, secret).token
        music._bind("82", secrets.token_urlsafe(32))
        with pytest.raises(ym.MusicError):
            music.resolve(key)
        with pytest.raises(ym.MusicError):
            await music.stream(link.split("/")[-1])
    asyncio.run(run())


def test_library_and_scoped_stream(tmp_path):
    async def run():
        music = ym.YandexMusic(tmp_path / "yandex.json", secrets.token_urlsafe(32))
        with pytest.raises(ym.MusicError):
            await music.browse({"action": "likes"})
        music._bind(81, secrets.token_urlsafe(32))
        api = music.api = Mock()
        song = Record(id="13:22", title="Трек", duration_ms=4200, available=True,
                      artists=[Record(name="Автор")], albums=[Record(id=22, title="Альбом")],
                      cover_uri="avatars.yandex.net/get-music/%%")
        api.search.return_value = Record(tracks=Record(results=[song, Record(id="upload")],
                                                       total=3, per_page=2))
        page = await music.browse({"action": "search", "query": " Автор "})
        api.search.assert_called_once_with("Автор", type_="track", page=0)
        track, = page["items"]
        assert page["more"] and track["source"] == "yandex" and track["duration"] == 4.2
        assert music.resolve(track["id"]) == "13" and track["album_id"] == "22"
        api.users_playlists_list.return_value = [Record(kind=4, title="Список")]
        assert (await music.browse({"action": "playlists"}))["playlists"][0]["id"] == "4"
        api.users_playlists.return_value = Record(tracks=[song, Record(id="upload")])
        api.users_likes_tracks.return_value = Record(tracks=[song] * 51)
        api.albums_with_tracks.return_value = Record(volumes=[[song]])
        api.tracks.return_value = [song]
        for action in ("album", "likes", "playlist"):
            result = await music.browse({"action": action, "id": "4", "page": int(action == "likes")})
            assert result == {"items": [track], "more": False}
        api.tracks.assert_called_with(["13"])
        url = "https://music.storage.yandex.net/audio"
        api.tracks_file_info.return_value = Record(download_info=Record(
            track_id=13, url=url, codec="flac", transport="raw", key=None))
        ticket = music.stream_path(track["id"]).split("/")[-1]
        assert await music.stream(ticket) == (url, "flac")
        api.search.side_effect = RuntimeError(music.token)
        with pytest.raises(ym.MusicError) as error:
            await music.browse({"action": "search", "query": "A"})
        assert music.token not in str(error.value) + json.dumps(music.status())
    asyncio.run(run())


def test_only_full_streams_from_expected_hosts():
    api = Mock()
    api.tracks_file_info.side_effect = TimeoutError()
    host = "https://storage.yandex.net/"
    preview = Mock(codec="mp3", preview=True, bitrate_in_kbps=320)
    api.tracks_download_info.return_value = [preview]
    with pytest.raises(ym.MusicError):
        ym.resolve_stream(api, "12")
    preview.get_direct_link.assert_not_called()
    full = Mock(codec="mp3", preview=False, bitrate_in_kbps=192, download_info_url=host+"info")
    full.get_direct_link.return_value = host+"audio"
    api.tracks_download_info.return_value.append(full)
    assert ym.resolve_stream(api, "12") == (host+"audio", "mp3")
    for url in ("http://storage.yandex.net/", "https://storage.yandex.net.example.org/",
                "https://127.0.0.1/", "https://test@storage.yandex.net/"):
        with pytest.raises(ym.MusicError):
            ym.media_url(url)


def test_packaged_client(tmp_path, monkeypatch):
    """Run against the actual distribution in the package job, without a network."""
    pytest.importorskip("yandex_music")
    token = secrets.token_urlsafe(32)
    url = "https://music.storage.yandex.net/song"

    def request(method, endpoint, **kwargs):
        responses = {
            "code": dict(device_code=secrets.token_urlsafe(32), user_code="12345678",
                         verification_url="https://ya.ru/device", expires_in=600, interval=5),
            "token": dict(access_token=token),
            "status": dict(result=dict(account=dict(uid=42, now="", serviceAvailable=True),
                                       permissions=None)),
            "search": dict(result=dict(searchRequestId="1", text="test", tracks=dict(
                type="track", total=1, perPage=20, order=0,
                results=[dict(id="13", title="Test", available=True)]))),
            "get-file-info": dict(result=dict(downloadInfo=dict(trackId="13", quality="lossless",
                codec="flac", bitrate=950, transport="raw", url=url, urls=[url]))),
        }
        name = endpoint.rsplit("/", 1)[-1]
        if name in ("search", "status", "get-file-info"):
            assert kwargs["headers"]["Authorization"].endswith(token)
        return Record(status_code=200, content=json.dumps(responses[name]).encode())

    async def run():
        music = ym.YandexMusic(tmp_path / "yandex.json", secrets.token_urlsafe(32))
        assert (await music.login("begin"))["code"] == "12345678"
        music.next_poll = 0
        assert (await music.login("finish"))["configured"]
        restored = ym.YandexMusic(music.path, music.secret.decode())
        item, = (await restored.browse({"action": "search", "query": "test"}))["items"]
        assert item["title"] == "Test"
        ticket = restored.stream_path(item["id"]).split("/")[-1]
        assert await restored.stream(ticket) == (url, "flac")

    monkeypatch.setattr("requests.request", request)
    asyncio.run(run())
