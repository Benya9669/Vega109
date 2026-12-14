import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest

from vega.app import ApiError, AppConfig, VegaApp
from vega.inputs import Inputs, PublicResolver, station
from vega.listening import Listening, claim_alarm
from vega.model import Track, UsbDac


def test_radio_directory_results_do_not_leak_urls(tmp_path, monkeypatch):
    from vega import radio_directory

    row = {"name":"Эфир","url_resolved":"https://radio.example.org/live","codec":"MP3",
           "hls":0,"bitrate":192,"countrycode":"RU"}
    fetch = AsyncMock(return_value=[row,row,{**row,"url_resolved":"http://192.168.10.1/"},
                                   {**row,"hls":1},{**row,"codec":"invalid"}])
    monkeypatch.setattr(radio_directory, "fetch", fetch)

    async def run():
        app = VegaApp(AppConfig(str(tmp_path),str(tmp_path/"cache"),"."))
        with pytest.raises(ApiError):
            await app.music_command({"action":"find_station","query":"x"})
        fetch.assert_not_awaited()
        command = {"action":"find_station","field":"tag","query":"jazz"}
        result = await app.music_command(command)
        assert len(result["items"]) == 1 and "https" not in str(result)
        assert not app.state.settings["stations"]
        assert fetch.await_args.args[0]["tag"]=="jazz"
        key = result["items"][0]["id"]
        await app.music_command({"action":"save_station","id":key})
        assert app.state.settings["stations"][0]["url"]==row["url_resolved"]
        assert (await app.music_command(command))["items"][0]["saved"]
        with pytest.raises(ApiError):
            await app.music_command({"action":"save_station","id":"missing"})
        assert not app.inputs.kind
        await app.state.close()
    asyncio.run(run())


def test_station_search_limits_and_expiry(monkeypatch):
    from vega import radio_directory

    rows = [{"name":str(i), "url":f"https://fm.example.org/{i}", "codec":"AAC", "hls":0}
            for i in range(50)]
    fetch = AsyncMock(return_value=rows)
    monkeypatch.setattr(radio_directory, "fetch", fetch)

    async def run():
        directory = radio_directory.Directory()
        command = {"query":"Jazz"}
        for _ in range(9):
            result = await directory.search(command, [])
            assert len(result["items"]) == 15
        assert len(directory.results) == 120
        key = result["items"][0]["id"]
        assert directory.pick(key)["name"] == "0"
        directory.results[key] = (0, rows[0])
        with pytest.raises(ValueError, match="Повторите"):
            directory.pick(key)
        async with directory.lock:
            with pytest.raises(ValueError, match="Дождитесь"):
                await directory.search(command, [])
        fetch.side_effect = asyncio.TimeoutError
        with pytest.raises(ValueError, match="недоступен"):
            await directory.search(command, [])
    asyncio.run(run())


def test_radio_public_only(monkeypatch):
    for url in ("file:///audio", "http://127.0.0.1/live", "http://[::1]/",
                "http://nas.local/stream", "https://user@a.example.org/stream",
                "http://127.1/", "http://12345678/"):
        with pytest.raises(ValueError):
            station("Вега", url)

    async def run():
        import aiohttp
        monkeypatch.setattr(aiohttp.resolver.ThreadedResolver, "resolve",
                            AsyncMock(return_value=[{"host": "192.168.10.1"}]))
        with pytest.raises(OSError):
            await PublicResolver().resolve("example.org")
    asyncio.run(run())


def test_alarm_daily_and_manual_mute(tmp_path):
    settings = {"alarm": "08:15"}
    due = datetime(2026, 12, 12, 8, 15)
    assert claim_alarm(settings, due)
    assert not claim_alarm(settings, due)
    assert claim_alarm(settings, due.replace(day=13))

    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.active_dac = UsbDac("test", 42, "usb", "DAC")
        app.audio.route_ready = True
        app.state.settings.update(alarm="08:15", muted=True)
        app.player.queue = [Track("a", "A")]
        app.player.play = AsyncMock(return_value=True)
        await app._check_alarm(due)
        app.state.settings["muted"] = False
        await app._check_alarm(due)
        app.player.play.assert_not_awaited()
        await app._check_alarm(due.replace(day=13))
        app.player.play.assert_awaited_once()
        await app.state.close()
    asyncio.run(run())


def test_scrobble_once_skip_seek_and_pause():
    tracker = Listening()
    track = Track("n", "Song")
    assert not tracker.observe(track, True, 0, 60, 10)
    assert not tracker.observe(track, True, 40, 60, 11)
    assert not tracker.observe(track, False, 40, 60, 12)
    assert not tracker.observe(track, True, 0, 60, 22)
    assert sum(tracker.observe(track, True, i, 60, 22+i) for i in range(1, 60)) == 1
    assert not tracker.observe(Track("s", "SMB", source="smb"), True, 60, 60, 100)


def test_receiver_exclusion_and_source_priority(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.inputs.available.update(airplay=True, dlna=True, spotify=True)
        app.active_dac = UsbDac("test", 42, "usb", "DAC")
        app.audio.route_ready = app.audio.eq_active = True
        app.audio.runner.run = AsyncMock(return_value=(3, "", ""))
        app.player.queue = [Track("a", "A")]
        app.player.position = 55
        app.player.pause = AsyncMock()
        app._sync_bluetooth_mute = AsyncMock()
        app.inputs._spawn = AsyncMock()
        procs = []

        async def launch(args, sink):
            assert sink == "vega_eq"
            assert not procs or procs[-1].terminate.called
            proc = Mock(returncode=None)
            done = asyncio.Event()
            proc.wait = done.wait
            proc.terminate.side_effect = done.set
            app.inputs._proc = proc
            procs.append(proc)
        app.inputs._spawn.side_effect = launch
        for kind in ("airplay", "dlna", "spotify"):
            await app.music_command({"action": "start", "kind": kind})
            await app._source_tick()
            assert app.active_source == kind and app.inputs.kind == kind
            assert app.player.position == 55 and app.player.current.id == "a"
            assert app._sync_bluetooth_mute.await_args.args[0]
        await app.set_source_mode("nextcloud")
        assert not app.inputs.kind and procs[-1].terminate.called
        assert app.player.pause.await_count == 3
        app.active_dac = None
        with pytest.raises(ApiError):
            await app.music_command({"action": "start", "kind": "dlna"})
        await app.state.close()
    asyncio.run(run())


def test_radio_does_not_pass_address_to_subprocess(tmp_path, monkeypatch):
    async def run():
        class Stream:
            async def iter_chunked(self, size):
                yield b"test"
                await asyncio.Event().wait()

        inputs = Inputs(tmp_path)
        inputs.available["radio"] = True
        fed = asyncio.Event()
        async def launch(args, sink, pipe):
            assert pipe and "pipe:0" in args and "pulse" in args and sink in args
            assert not any("example.org" in arg for arg in args)
            proc = Mock(returncode=0)
            proc.stdin.drain = AsyncMock()
            proc.stdin.write.side_effect = lambda _: fed.set()
            inputs._proc = proc
        inputs._spawn = launch
        client = AsyncMock()
        request = AsyncMock()
        request.__aenter__.return_value = Mock(status=200, content_type="audio/mpeg", content=Stream())
        client.__aenter__.return_value.get = Mock(return_value=request)
        monkeypatch.setattr("vega.inputs.aiohttp.ClientSession", Mock(return_value=client))
        monkeypatch.setattr("vega.inputs.aiohttp.TCPConnector", Mock())
        await inputs.start("radio", "usb", station("Radio", "https://a.example.org/live"))
        await asyncio.wait_for(fed.wait(), 1)
        await inputs.stop()
        assert not inputs.kind
    asyncio.run(run())

def test_library_to_radio_clock_and_same_dac_recreation(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.inputs.available["radio"] = True
        item = station("Test", "https://a.example.org/stream")
        app.state.settings.update(stations=[item],hifi={"match_rate":True})
        app.active_source = "nextcloud"
        app.active_dac = UsbDac("one",42,"usb","DAC")
        app.player.queue = [Track("a","A",sample_rate=96000)]
        app.player.index = 0
        app.player.position = 55
        app.player.playing = app.player.loaded = True
        app.player.mpv = Mock(set_property=AsyncMock(),get_property=AsyncMock(return_value=True),cache_seconds=60)
        app.audio.route_ready = True
        app._output_sig = app._output_signature(app.active_dac)
        assert app._output_sig[-1] == 96000
        app._sync_bluetooth_mute = AsyncMock()
        app.audio.configure_output = AsyncMock(return_value={"route_ready":True})
        app.audio.use_source = AsyncMock()
        app.audio.runner.run = AsyncMock(return_value=(0,"",""))
        async def radio(url,sink):
            await asyncio.Event().wait()
        app.inputs._radio = radio
        await app.music_command({"action":"start","kind":"radio","id":item["id"]})
        assert app.audio.configure_output.await_args.args[-1] == 0
        assert not app.player.playing and app.player.position == 55
        assert app.inputs.kind == app.active_source == "radio"
        app.audio.list_dacs = AsyncMock(return_value=[UsbDac("one",43,"usb","DAC")])
        await app.on_audio_refresh()
        assert app.inputs.station_id == item["id"] and not app.inputs.error
        assert app.active_source == "radio" and not app.player.playing
        app.audio.list_dacs.return_value = [UsbDac("two",44,"other","DAC")]
        await app.on_audio_refresh()
        assert not app.inputs.kind and app.inputs.error
        await app.state.close()
    asyncio.run(run())
