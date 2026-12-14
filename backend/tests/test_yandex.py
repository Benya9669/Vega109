import asyncio
import json
import secrets
from types import SimpleNamespace as Record
from unittest.mock import AsyncMock, Mock

import pytest

from vega import yandex as ym
from vega.app import AppConfig, VegaApp
from vega.model import Track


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
        assert await music.stream(ticket) == ym.Stream(url, "flac")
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
    assert ym.resolve_stream(api, "12") == ym.Stream(host+"audio", "mp3")
    for url in ("http://storage.yandex.net/", "https://storage.yandex.net.example.org/",
                "https://127.0.0.1/", "https://test@storage.yandex.net/"):
        with pytest.raises(ym.MusicError):
            ym.media_url(url)


def test_packaged_client(tmp_path, monkeypatch):
    """Run against the actual distribution in the package job, without a network."""
    pytest.importorskip("yandex_music")
    token = secrets.token_urlsafe(32)
    url = "https://music.storage.yandex.net/song"

    events = []
    def request(method, endpoint, **kwargs):
        def entry(number):
            return dict(type="track", liked=False, track=dict(id=number, title="Test", available=True))
        events.append(endpoint.rsplit("/", 1)[-1])
        responses = {
            "code": dict(device_code=secrets.token_urlsafe(32), user_code="12345678",
                         verification_url="https://ya.ru/device", expires_in=600, interval=5),
            "token": dict(access_token=token),
            "new": dict(result=dict(radioSessionId="fixture", batchId="first", sequence=[entry("13")])),
            "tracks": dict(result=dict(batchId="next", sequence=[entry("13"),entry("14")])),
            "feedback": dict(result=dict(success=True)),
            "status": dict(result=dict(account=dict(uid=42, now="", serviceAvailable=True),
                                       permissions=None)),
            "search": dict(result=dict(searchRequestId="1", text="test", tracks=dict(
                type="track", total=1, perPage=20, order=0,
                results=[dict(id="13", title="Test", available=True,
                              coverUri="music-avatars.music.yandex.net/get-music-content/1/test/%%")]))),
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
        assert restored.art[item["id"]].startswith("music-avatars.music.yandex.net/")
        ticket = restored.stream_path(item["id"]).split("/")[-1]
        assert await restored.stream(ticket) == ym.Stream(url, "flac")
        station, songs = await restored.start_station({})
        restored.station = station
        await restored.feedback(station, None, 0, songs[0])
        assert events[-2:] == ["feedback", "feedback"]
        following, = await restored.refill(station, songs)
        assert restored.resolve(following.id) == "14"
        await restored.feedback(station, songs[0], 5.2, following)
        assert events[-2:] == ["feedback", "feedback"]

    monkeypatch.setattr("requests.request", request)
    asyncio.run(run())


def song(number):
    return Record(id=number, title="Song", albums=[Record(id=8,title="Album")],
                  artists=[Record(id=7,name="Artist")], duration_ms=45000, available=True, cover_uri=None)


def test_collection_and_edits(tmp_path):
    async def run():
        music = ym.YandexMusic(tmp_path/"login", secrets.token_urlsafe(32))
        music._bind(42, secrets.token_urlsafe(32))
        api = music.api = Mock()
        artist = song(1).artists[0]
        api.search.return_value = Record(artists=Record(total=1,per_page=20,results=[artist]))
        cards = await music.browse(dict(action="search", kind="artist", query="Artist"))
        assert cards["cards"][0]["id"] == "7"
        api.artists_tracks.return_value = Record(tracks=[song(1)])
        item, = (await music.browse(dict(action="artist",id=7)))["items"]
        assert item["artist_id"] == "7"
        key = item["id"]
        playlist = Record(kind=2,owner=Record(uid=42),title="Mine",revision=7,
                          tracks=[Record(id="uuid"),Record(id=1)])
        api.users_playlists_create.return_value = playlist
        assert (await music.browse(dict(action="create", title=" Mine ")))["id"] == "2"
        api.users_playlists_create.assert_called_once_with("Mine", visibility="private")
        api.users_playlists.return_value = playlist
        api.tracks.return_value = [song(1)]
        data = await music.browse(dict(action="playlist",id=2))
        assert data["items"][0]["playlist_index"] == 1
        await music.browse(dict(action="insert",song=key,album=8,id=2))
        api.users_playlists_insert_track.assert_called_once_with("2","1","8",at=0,revision=7)
        remove = dict(action="remove",song=key,id=2,index=1,revision=6)
        with pytest.raises(ym.MusicError):
            await music.browse(remove)
        api.users_playlists_delete_track.assert_not_called()
        await music.browse(dict(remove, revision=7))
        api.users_playlists_delete_track.assert_called_once_with("2",1,2,revision=7)
        playlist.owner.uid = 99
        with pytest.raises(ym.MusicError):
            await music.browse(dict(remove, revision=7))
        api.users_likes_playlists.return_value = [Record(playlist=playlist)]
        assert (await music.browse(dict(action="saved")))["cards"][0]["id"] == "99:2"
        assert "revision" not in await music.browse(dict(action="playlist", id="99:2"))
        api.users_playlists.assert_called_with("2", user_id="99")
        await music.browse(dict(action="like", song=key))
        api.users_likes_tracks_add.assert_called_once_with("1")
        api.users_likes_tracks.return_value = Record(tracks=[song(1)])
        assert await music.liked_ids() == {"ids":[key]}
        await music.browse(dict(action="unlike",song=key))
        api.users_likes_tracks_remove.assert_called_once_with("1")
        with pytest.raises(ym.MusicError):
            await music.browse(dict(action="like",song="1"))
    asyncio.run(run())


def test_wave_follows_player_not_browser(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path), str(tmp_path)))
        music, player = app.yandex, app.player
        music._bind(42, secrets.token_urlsafe(32))
        api = music.api = Mock()
        api.rotor_stations_list.return_value = [Record(station=Record(
            id=Record(type="genre",tag="rock"), name="Рок"))]
        with pytest.raises(ym.MusicError):
            await music.start_station({"station":"genre:rock"})
        await music.browse({"action":"stations"})
        api.rotor_session_new.return_value = Record(radio_session_id="fixture", batch_id="first",
                                                    sequence=[Record(track=song(i)) for i in [1,2]])
        api.rotor_session_tracks.return_value = Record(batch_id="second",
            sequence=[Record(track=song(i)) for i in [2,3,3,4]])
        station, player.queue = await music.start_station({"station":"genre:rock"})
        assert station.seed == "genre:rock"
        player.index, player.playing = 0, True
        music.station, station.revision = station, player.revision
        app._station_tick()
        await app._station_task
        assert [music.resolve(t.id) for t in player.queue] == ["1","2","3","4"]
        assert station.revision == player.revision
        assert music.snapshot(player.revision)["wave"] == "Рок"
        api.rotor_session_feedback_radio_started.assert_called_once()
        player.position = 5
        app._station_tick()
        player.index = 1
        await app._station_step(station, False)
        api.rotor_session_feedback_skip.assert_called_once()
        station.position = 44
        player.index = 2
        await app._station_step(station, False)
        api.rotor_session_feedback_track_finished.assert_called_once()
        async def edit_during_fetch(*args):
            await player.add([Track("mine", "Manual")])
            return [Track("obsolete", "Late result")]
        music.refill = edit_during_fetch
        await app._station_step(station, True)
        app._station_tick()
        assert player.queue[-1].id == "mine" and music.station is None
        assert not music.snapshot(player.revision)["wave"]
        assert not player.mpv
    asyncio.run(run())


def test_station_trims_history_only(tmp_path):
    app = VegaApp(AppConfig(str(tmp_path),str(tmp_path),str(tmp_path)))
    player = app.player
    player.queue = [Track(str(i),"Track") for i in range(111)]
    player.index = 109
    current = player.current
    player.extend_station([Track("111","New")])
    assert player.current is current and player.index == 100
    assert player.queue[-1].id == "111"
    assert app.state.queue[100]["id"] == current.id


def test_lossless_transport_and_seeking(tmp_path):
    pytest.importorskip("cryptography")
    url = "https://music.storage.yandex.net/song"
    key = secrets.token_bytes(16)
    raw = Record(track_id="12", url=url, transport="raw", codec="mp3", key=None)
    encoded = Record(track_id="12:123", url=url, transport="encraw", codec="flac-mp4", key=key.hex())
    api = Mock()
    api.tracks_file_info.side_effect = lambda n, **kw: Record(
        download_info=raw if kw["transport"] == "raw" else encoded)
    music = ym.YandexMusic(tmp_path / "session", secrets.token_hex())
    music._bind("2", secrets.token_hex())
    music.api = api
    ticket = music.stream_path("ym-" + music.scope[:20] + "-12").split("/")[-1]
    stream = asyncio.run(music.stream(ticket))
    assert stream.codec == "flac-mp4" and stream.key == key
    assert asyncio.run(music.stream(ticket)) is stream and api.tracks_file_info.call_count == 2
    assert url not in repr(stream) and key.hex() not in repr(stream)
    data = secrets.token_bytes(72000)
    encrypted = stream.decoder(200, "").update(data)
    for n in (0, 15, 16, 395):
        decoder = stream.decoder(206, f"bytes {n}-71999/72000")
        assert decoder.update(encrypted[n:4096]) + decoder.update(encrypted[4096:]) == data[n:]
    with pytest.raises(ym.MusicError):
        stream.decoder(206, "")
    encoded.track_id = "13"
    assert ym.resolve_stream(api, "12").codec == "mp3"
    encoded.track_id, encoded.key = "12", "invalid"
    assert ym.resolve_stream(api, "12").codec == "mp3"
    asyncio.run(music.login("logout"))
    assert not music.variants


def test_artwork_metadata_and_recovery(tmp_path, monkeypatch):
    music = ym.YandexMusic(tmp_path / "session", secrets.token_hex())
    music._bind("2", secrets.token_hex())
    music.api = Mock()
    uri = "avatars.mds.yandex.net/get-music/123/"
    album = Record(id="4", title="Album", cover_uri="https://" + uri + "%25%25")
    song = Record(id="1", title="Title", artists=[], albums=[album], duration_ms=9000)
    track = music._track(song)
    assert track["cover_art"] == "ym-art-" + track["id"]
    music.art.clear()
    music.api.tracks.return_value = [song]
    fetch = AsyncMock(side_effect=[ValueError(), (b"ok", "")])
    monkeypatch.setattr(ym.podcasts, "fetch", fetch)
    monkeypatch.setattr(ym, "thumbnail", lambda data, size: data)
    assert asyncio.run(music.cover(track["id"], 700)) == b"ok"
    assert [c.args[0] for c in fetch.await_args_list] == ["https://" + uri + s for s in ("600x600", "400x400")]
    assert music.art[track["id"]] == uri + "%%"
    assert ym.artwork_uri(Record(cover=Record(items_uri=["//" + uri + "%%"]))) == uri + "%%"
    for host in ("avatars.yandex.net.example.com", "avatars.yandex.net@localhost", "avatars.yandex.ru:80"):
        assert not ym.artwork_uri(Record(cover_uri=host + "/test"))


def test_music_avatars_tracks_cards_and_restored_queue(tmp_path, monkeypatch):
    from vega.collection import Collection

    music = ym.YandexMusic(tmp_path / "session", secrets.token_hex())
    music._bind("2", secrets.token_hex())
    music.api = Mock()
    uri = "music-avatars.music.yandex.net/get-music-content/18132539/4be5b15e.a.40982327-1/"
    entry = song(148366228)
    entry.cover_uri = uri + "%%"
    music.api.tracks.return_value = [entry]
    fetch = AsyncMock(return_value=(b"jpeg", ""))
    monkeypatch.setattr(ym.podcasts, "fetch", fetch)
    monkeypatch.setattr(ym, "thumbnail", lambda data, size: data)

    track = music._track(entry)
    assert music.art[track["id"]] == entry.cover_uri
    assert asyncio.run(music.cover(track["cover_art"][7:], 700)) == b"jpeg"
    fetch.assert_awaited_once_with("https://" + uri + "600x600")
    music.api.tracks.assert_not_called()
    card = music._card(Record(id=1, title="Album", cover_uri="https://" + uri + "%25%25"), "album")
    assert asyncio.run(music.cover(card["cover_art"][7:], 96)) == b"jpeg"
    fetch.assert_awaited_with("https://" + uri + "200x200")

    legacy = dict(track, cover_art=None)
    catalogue = Collection(tmp_path / "history.sqlite")
    catalogue.save(music.scope, [legacy], "played")
    saved, = catalogue.page((music.scope,), "history", "", 0)["items"]
    music.art.clear()
    assert saved["cover_art"] == Track.from_json(legacy).to_json()["cover_art"] == track["cover_art"]
    assert asyncio.run(music.cover(saved["cover_art"][7:], 300)) == b"jpeg"
    music.api.tracks.assert_called_once_with(["148366228"])
    fetch.assert_awaited_with("https://" + uri + "600x600")
    assert Track.from_json(dict(legacy, source="nextcloud")).to_json()["cover_art"] is None
    for host in ("music-avatars.music.yandex.net.local", "music-avatars.music.yandex.net@localhost",
                 "music-avatars.music.yandex.net:443", "other.music.yandex.net"):
        assert not ym.artwork_uri(Record(cover_uri="https://" + host + "/cover/%%"))
