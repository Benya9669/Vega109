import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from vega import hifi
from vega.app import ApiError, AppConfig, VegaApp
from vega.model import Track, UsbDac


def test_filters_and_channel_levels():
    for value in ({"balance": 101}, {"loudness": 1}, {"bands": [[50, 0, 0]] * 3},
                  {"bands": [[90, 1, float("nan")]] * 3}, {"mode": "bad"}):
        with pytest.raises(ValueError):
            hifi.options(value)
    assert hifi.channels(40, -100) == (40, 0)
    assert hifi.channels(40, 50) == (20, 40)
    assert max(hifi.graphic_gains([0] * 8, True)) == 0
    config = hifi.filter_config(hifi.options({"loudness": True}), "usb")
    args = config["context.modules"][-1]["args"]
    assert args["playback.props"]["target.object"] == "usb"
    graph = args["filter.graph"]
    assert len(graph["inputs"]) == len(graph["outputs"]) == 2
    assert len(graph["links"]) == 4  # only loudness, neutral bands bypassed
    assert all(link["output"][0] == link["input"][0] for link in graph["links"])
    assert graph["nodes"][0]["control"]["Gain 1"] < 1


def test_ten_band_compatibility_and_preview():
    old = [[90, 1, -3], [1000, 1, 0], [8000, 1, 4]]
    cfg = hifi.options({"bands":old})
    assert len(cfg["bands"])==10 and cfg["bands"][:3]==old
    assert len(old)==3
    assert hifi.preview({"bands":hifi.DEFAULT["bands"]})["curve"]==[0]*151
    result = hifi.preview({"text":"Preamp: -1 dB\nFilter 1: ON PK Fc 200 Hz Gain +4 dB Q 1.4"})
    assert result["curve"][50]==4 and result["headroom"]==4
    for bad in ("","Filter 1: ON LP Fc 80 Hz Gain 3 dB Q 1", "Filter 2: ON PK Fc 70 Hz Gain 20 dB Q 2"):
        with pytest.raises(ValueError):
            hifi.preview({"text":bad})


def test_shelf_curve_types_and_headroom():
    result = hifi.preview({"text": "Filter 1: ON LSC Fc 200 Hz Gain -10 dB Q 2\n"
                           "Filter 2: ON HSC Fc 2000 Hz Gain 0 dB Q 0.71"})
    assert result["filter_types"] == ["LS", "HS"] + ["PK"]*8
    assert result["curve"][50] == -5
    assert 4 < max(result["curve"]) <= result["headroom"] + .01
    cfg = hifi.options({key:result[key] for key in ("bands", "filter_types")})
    filters, gain = hifi.peq_controls(cfg, 50)
    assert filters == [("bq_lowshelf", 200, 2, -10)]
    assert gain == pytest.approx(10**(-result["headroom"]/20))
    high = hifi.preview({"text": "Filter 1: ON HS Fc 2000 Hz Gain 6 dB Q 0.707"})
    assert high["curve"][0] == 0 and high["curve"][100] == 3 and high["curve"][-1] == 6
    for types in (["LS"], "PK", [None]*10, [[]]*10, ["unknown"]*10):
        with pytest.raises(ValueError):
            hifi.preview({"bands": cfg["bands"], "filter_types": types})


def test_crossfeed_and_compensation():
    with pytest.raises(ValueError):
        hifi.options({"crossfeed": "yes"})
    levels = [hifi.compensation(i) for i in range(101)]
    assert levels == sorted(levels,reverse=True) and levels[20]==1 and levels[80]==0
    assert hifi.graphic_gains([0]*8, True, 50)[3]==-2.5
    cfg = hifi.options({"mode":"parametric", "loudness":True, "crossfeed":True})
    graph = hifi.filter_config(cfg, "test", 50)["context.modules"][-1]["args"]["filter.graph"]
    assert graph["outputs"]==["Lmix:Out","Rmix:Out"]
    assert {"output":"R1:Out","input":"Llow:In"} in graph["links"]
    assert {"output":"L1:Out","input":"Rlow:In"} in graph["links"]
    assert all(v in (1,0) for v in hifi.loudness_params(cfg, 85)[1::2])
    assert hifi.loudness_params(cfg, 20)[3::6]==[5,5]


def test_volume_updates_loudness_only_on_change(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.audio.runner.run=AsyncMock(return_value=(0,"",""))
        app.audio.eq_active=True
        app.audio.eq_node_id=9
        app.audio.active=app.active_dac=UsbDac("one", 4, "usb", "DAC")
        app.state.settings["hifi"]=hifi.options({"loudness":True,"mode":"parametric"})
        def updates():
            return [c.args[0] for c in app.audio.runner.run.await_args_list if c.args[0][0]=="pw-cli"]
        await app.set_volume(40)
        await app.set_volume(41)
        assert len(updates())==1 and "L0:Gain" in updates()[0][-1]
        await app.set_volume(75)
        assert len(updates())==2
        app.state.settings["hifi"]["mode"]="direct"
        await app.set_volume(40)
        assert len(updates())==2
        await app.state.close()
    asyncio.run(run())


def test_independent_source_levels_and_profile_slots(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path),str(tmp_path/"cache"),"."))
        app.audio.active=app.active_dac=UsbDac("one", 4, "usb", "DAC")
        app.audio.runner.run=AsyncMock(return_value=(0,"",""))
        app._configure_output_locked=AsyncMock()
        await app.set_volume(40,muted=True)
        for levels in ({"bad":15},{"usb":101},{"smb":False},{"radio":-1},[]):
            with pytest.raises(ApiError):
                await app.set_hifi({"action":"levels","levels":levels})
        await app.set_hifi({"action":"levels","levels":{"bluetooth":75,"usb":25}})
        await app.audio.use_source("bluetooth")
        assert app.snapshot()["volume"]["effective"]==30
        assert app.audio.runner.run.await_args_list[-2].args[0][-2:]==["30%","30%"]
        assert app.audio.runner.run.await_args.args[0][-1]=="1"
        await app.audio.use_source("usb")
        assert app.snapshot()["volume"]["effective"]==10
        assert app.state.settings["volume"]==40
        app.state.settings.update(hifi=hifi.options({"gapless":True,"mode":"direct"}))
        app.player.queue=[Track("1","song"),Track("2","other",source="usb")]
        app.player.loaded=True
        assert app.player._candidate() is None
        await app.set_hifi({"action":"save","uid":"one"})
        await app.set_hifi({"options":{"mode":"parametric","crossfeed":True}})
        await app.set_hifi({"action":"save","uid":"one","slot":"B"})
        assert app.devices_snapshot()["profiles"]["B"]["matches"]
        await app.set_hifi({"action":"restore","uid":"one","slot":"A"})
        assert app.state.settings["hifi"]["mode"]=="direct"
        assert not app.devices_snapshot()["profiles"]["B"]["matches"]
        await app.set_hifi({"action":"restore","uid":"one","slot":"B"})
        assert app.state.settings["hifi"]["crossfeed"]
        assert app.state.settings["source_levels"]["usb"]==25
        app.state.settings["dac_profiles"]["one"]["hifi"] = {"bands": []}
        assert app.devices_snapshot()["profiles"]["A"] is None
        with pytest.raises(ApiError):
            await app.set_hifi({"action":"restore","uid":"one","slot":"A"})
        assert app.state.settings["hifi"]["crossfeed"]
        for slot,uid in (("bad","one"),("B","other")):
            with pytest.raises(ApiError):
                await app.set_hifi({"action":"restore","uid":uid,"slot":slot})
        await app.state.close()
    asyncio.run(run())


def test_live_mode_refresh_notifies_without_route_rebuild(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        active = UsbDac("one", 1, "usb", "DAC", state="running")
        app.active_dac = active
        app._previous_uids = {"one"}
        app._output_sig = app._output_signature(active)
        app.audio.route_ready = True
        app.audio.actual_rate = 192000
        app.audio.actual_format = "S32_LE"
        assert app.format_snapshot()["actual_rate"] == 0
        app.audio.list_dacs = AsyncMock(return_value=[
            UsbDac("one", 1, "usb", "DAC", state="running", live_mode=("S16_LE", 48000, "alsa"))
        ])
        app._configure_output_locked = AsyncMock()
        app.notify = Mock()
        await app.on_audio_refresh()
        assert app.format_snapshot()["actual_source"] == "alsa"
        assert app.format_snapshot()["actual_rate"] == 48000
        assert app.format_snapshot()["requested_rate"] == 0
        await app.on_audio_refresh()
        app.notify.assert_called_once()
        app._configure_output_locked.assert_not_awaited()

    asyncio.run(run())


def test_profile_by_uid_and_rate(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        await app.set_hifi({"options": {"mode": "direct", "match_rate": True}})
        app.active_dac = UsbDac("one", 1, "usb", "DAC")
        app.active_source = "nextcloud"
        app.player.queue = [Track("id", "track", sample_rate=96000)]
        assert app._target_rate() == 96000
        app.active_source = "bluetooth"
        assert app._target_rate() == 0
        await app.set_hifi({"action": "save", "uid": "one"})
        with pytest.raises(ApiError):
            await app.set_hifi({"action": "restore", "uid": "two"})
        app._configure_output_locked = AsyncMock()
        app.state.settings["hifi"]["mode"] = "graphic"
        app.active_dac.node_id = 5
        await app.set_hifi({"action": "restore", "uid": "one"})
        assert app.state.settings["hifi"]["mode"] == "direct"
        app.audio.runner.run = AsyncMock(return_value=(0, "", ""))
        app.audio._graph = AsyncMock(return_value=[])
        app.active_dac.device_id = 4
        fmt, rate, error = await app.audio._apply_device_format(app.active_dac, "S24_LE", 96000)
        assert not fmt and not rate and error
        assert "UNKNOWN" in app.audio.runner.run.await_args.args[0][-1]
        await app.state.close()
    asyncio.run(run())


def test_prefetch_transition_and_invalidation(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        p = app.player
        app.state.settings["hifi"] = {"gapless": True}
        p.queue = [Track(str(i), str(i)) for i in range(3)]
        p.mpv = Mock(is_alive=Mock(return_value=True), command=AsyncMock(),
                     get_property=AsyncMock(return_value=[{"id": 10}, {"id": 11}]))
        p.stream_url_provider = AsyncMock(return_value="file:///test")
        p.loaded = p.playing = p.wanted_playing = True
        await p._prefetch()
        assert p._queued[0] is p.queue[1]
        await p._handle_end_file({"reason": "eof", "playlist_entry_id": 10})
        assert p.index == 1 and p.playing and p.position == 0
        assert p.mpv.command.await_count == 2
        await p._prefetch()
        await p.remove(2)
        assert not p._queued
        p.mpv.command.assert_awaited_with(["playlist-clear"])
        await app.state.close()
    asyncio.run(run())
