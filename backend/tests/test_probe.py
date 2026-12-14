import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from vega import probe
from vega.app import ApiError, AppConfig, VegaApp
from vega.model import UsbDac


def test_pcm_path_separates_file_decoder_and_output(tmp_path):
    from vega.model import Track
    from vega.mpv import AudioInfo

    async def run():
        app = VegaApp(AppConfig(str(tmp_path),str(tmp_path/"cache"),"."))
        app.active_dac = UsbDac("one",7,"usb","DAC",state="running",live_mode=("S32_LE",44100,"alsa"))
        app.active_source = "nextcloud"
        app.player.playing = app.player.loaded = True
        song = Track("1","song",suffix="flac",sample_rate=96000,bit_depth=24,bitrate=2814)
        app.player.queue = [song]
        app.player.index = 0
        app.player._audio_track = song
        app.player._mpv_audio = AudioInfo(decoder={"format":"s32","rate":96000,"channels":2},
                                          output={"format":"float","rate":48000,"channels":2})
        path = "\n".join(app.snapshot()["signal_details"])
        assert "FLAC · 24 бит · 96 кГц · 2814 кбит/с" in path
        assert "Декодер mpv · PCM s32 · 96 кГц" in path and "Выход mpv · PCM float · 48 кГц" in path
        assert "mpv меняет частоту" in path and "Частота меняется после mpv" in path
        flow = app.snapshot()["signal_flow"]
        assert [row["detail"] for row in flow if row["icon"] == "change"] == ["96 → 48 кГц", "48 → 44,1 кГц"]
        assert any(row["icon"] == "usb" and "32 бит" in row["detail"] for row in flow)
        app.active_source = "bluetooth"
        assert not any("mpv" in s for s in app.snapshot()["signal_details"])
        app.player.loaded = False
        assert not app.player.snapshot()["pcm"]
        await app.state.close()
    asyncio.run(run())


def test_graph_reports_only_unambiguous_active_stream():
    node = {"type":"PipeWire:Interface:Node", "id":12, "info":{
        "props":{"application.process.id":"45", "media.class":"Stream/Output/Audio"},
        "state":"running", "params":{"Format":[{"format":"F32P", "rate":96000}]}}}
    link = {"type":"PipeWire:Interface:Link",
            "info":{"state":"active", "input-node-id":7, "output-node-id":12}}
    graph = [node, link]
    assert probe.stream_info(graph,45,None,7,2) == {
        "format":"F32P", "rate":96000, "linked":True, "age_s":2}
    assert not probe.stream_info(graph,45,None,7,21)
    assert not probe.stream_info(graph,45,set(),7,1)
    assert not probe.stream_info(graph,44,None,7,1)
    assert not probe.stream_info(graph+[node],45,None,7,1)
    assert not probe.stream_info(graph,None,{12},3,1)["linked"]
    assert probe.stream_info(graph,None,{12},7,1)["linked"]
    node["info"]["state"] = "idle"
    assert not probe.stream_info(graph,None,{12},7,1)


def test_comparison_requires_overlapping_frames(monkeypatch):
    async def run():
        frames = {1:[(i/10,[-72,-72]) for i in range(10)],
                  2:[(i/10,[-19,-25]) for i in range(10)]}

        async def sample(meter, until):
            return frames[meter]
        monkeypatch.setattr(probe, "_frames", sample)
        monkeypatch.setattr(probe, "pcm_position", Mock(side_effect=[101,102,102,102,None,None,None,None]))
        first = await probe.measure(1,2,"1")
        assert first["pcm"] == "moving"
        def diagnosis(data):
            return probe.describe(dict(data,stream={},source="USB",activity="mpv"))[-1]
        assert "На входе EQ есть сигнал" in diagnosis(first)
        frames[2] = [(1+t, peaks) for t,peaks in frames[2]]
        second = await probe.measure(1,2,"1")
        assert second == {"pcm":"unknown", "eq_dbfs":[], "output_dbfs":[]}
        assert "измерить не удалось" in diagnosis(second)
        frames[2] = []
        third = await probe.measure(1,2,"1")
        assert third["pcm"] == "unknown" and "громком фрагменте" in diagnosis(third)
        assert (await probe.measure(1,None,None))["eq_dbfs"] is None
    asyncio.run(run())


def test_cancellation_releases_both_taps():
    async def run():
        meters = [Mock(subscribe=Mock(return_value=asyncio.Queue())) for _ in range(2)]
        task = asyncio.create_task(probe.measure(*meters,None))
        await asyncio.sleep(.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for meter in meters:
            meter.unsubscribe.assert_called_once_with(meter.subscribe.return_value)
    asyncio.run(run())


def test_check_signal_has_no_routing_side_effects(tmp_path, monkeypatch):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path),str(tmp_path/"cache"),"."))
        app.active_dac = UsbDac("one",7,"usb","DAC",alsa_card="2")
        app.active_source = "bluetooth"
        app.audio.bluetooth_nodes[12] = ("abc","running")
        app._bt_streaming = app.bluetooth.transport_active = True
        app.audio.runner.run = AsyncMock()
        async def sample(output,eq,card):
            assert output is app.meter and eq is None and card == "2"
            return {"pcm":"moving", "output_dbfs":[-10,-9], "eq_dbfs":None}
        monkeypatch.setattr(probe,"measure",sample)
        result = await app.check_signal()
        assert result["source"] == "Bluetooth" and "A2DP активен" in result["summary"][0]
        assert app.diagnostics()["last_signal_check"] == result
        async def interrupted(*args):
            async with asyncio.timeout(1):
                with pytest.raises(ApiError,match="уже идёт"):
                    await app.check_signal()
            app.active_dac = UsbDac("two",7,"usb","DAC")
            return {}
        monkeypatch.setattr(probe,"measure",interrupted)
        with pytest.raises(ApiError,match="изменился"):
            await app.check_signal()
        app.state.settings["muted"] = True
        with pytest.raises(ApiError,match="выключен"):
            await app.check_signal()
        assert app.diagnostics()["last_signal_check"] == result
        app.audio.runner.run.assert_not_awaited()
        assert not app.meter.listeners and not app.eq_meter.listeners
        await app.state.close()
    asyncio.run(run())
