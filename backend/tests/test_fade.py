import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from vega.app import ApiError, AppConfig, VegaApp
from vega.model import Track, UsbDac


class Runner:
    def __init__(self):
        self.commands = []
        self.levels = {"usb": .75, "replacement": 1.}
        self.transitions = []
        self.fail_restore = False
        self.started = asyncio.Event()

    async def run(self, argv, timeout):
        self.commands.append(argv)
        if argv[0] != "pw-cli":
            return 0, "", ""
        name = argv[2]
        prop = "Prop: key Spa:Pod:Object:Param:Props:volume (65539), flags 00000000"
        if argv[1] == "enum-params":
            return 0, f"{prop}\n  Float {self.levels[name]}", ""
        params = json.loads(argv[4])
        value = params["volume"]
        if self.fail_restore and value:
            return 0, "", "Error: unknown global"
        self.levels[name] = value
        self.transitions.append((name, value, params.get("volumeRampTime", 0)))
        self.started.set()
        return 0, prop, ""


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr("vega.fade.SETTLE", 0)
    vega = VegaApp(AppConfig(str(tmp_path/"state"), str(tmp_path/"cache"), str(tmp_path)))
    audio = vega.audio
    audio.runner = Runner()
    audio.active = vega.active_dac = UsbDac("one", 7, "usb", "DAC", state="running")
    audio.devices = [audio.active]
    audio._graph_payload = []
    audio.route_ready = True
    vega.active_source = "nextcloud"
    vega.player.queue = [Track("one", "Test")]
    vega.player.index = 0
    vega.player.playing = True
    vega._sync_bluetooth_mute = AsyncMock()
    return vega


def test_bt_takeover_holds_until_pause_and_does_not_repeat(app):
    async def run():
        runner = app.audio.runner
        app.bluetooth.devices = [{"connected": True}]
        app.bluetooth.transport_active = True

        async def pause():
            assert runner.levels["usb"] == 0
            app.player.playing = False

        async def sync(mute, force=False):
            assert not app.player.playing and not mute
            if force:
                assert runner.levels["usb"] == 0

        app.player.pause = pause
        app._sync_bluetooth_mute = sync
        await app._source_tick()
        assert app.active_source == "bluetooth"
        await app._source_tick()
        assert runner.transitions == [("usb", 0, 64), ("usb", 0, 0), ("usb", .75, 64), ("usb", .75, 0)]
        assert app.audio.fade.count == 1

    asyncio.run(run())


def test_nested_switch_keeps_user_volume_and_mute_on_error(app):
    async def run():
        runner = app.audio.runner
        with pytest.raises(RuntimeError, match="route"):
            async with app._transition(True):
                async with app._transition(True):
                    await app.set_volume(volume=33, muted=True)
                assert runner.levels["usb"] == 0
                raise RuntimeError("route")
        async with app._transition(True):
            assert runner.levels["usb"] == .75
        assert runner.transitions == [("usb", 0, 64), ("usb", 0, 0), ("usb", .75, 0)]
        assert app.state.settings["muted"] and app.state.settings["volume"] == 33
        assert [c for c in runner.commands if c[1] == "set-mute"] == [["wpctl", "set-mute", "7", "1"]]
        await app.state.close()

    asyncio.run(run())


def test_cancel_during_ramp_restores_gain(app, monkeypatch):
    monkeypatch.setattr("vega.fade.SETTLE", .01)

    async def switch():
        async with app._transition(True):
            pytest.fail("should cancel during ramp")

    async def run():
        task = asyncio.create_task(switch())
        await asyncio.wait_for(app.audio.runner.started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert app.audio.runner.levels["usb"] == .75
        assert not app.audio.fade.busy and not app.audio.fade.pending

    asyncio.run(run())


def test_restore_backoff_and_unknown_graph(app):
    async def run():
        fade = app.audio.fade
        async with app._transition(True):
            app.audio.runner.fail_restore = True
        assert fade.pending and fade.last_error and not fade.retry_due
        app.audio.devices = []
        app.audio._graph_payload = None
        await fade.restore()
        assert fade.pending
        app.audio.devices = [app.active_dac]
        app.audio._graph_payload = []
        app.audio.runner.fail_restore = False
        fade.retry_at = 0.001
        assert fade.retry_due
        await fade.restore()
        assert app.audio.runner.levels["usb"] == .75
        assert not fade.pending and not fade.last_error

    asyncio.run(run())


@pytest.mark.parametrize("initial", ["0.0", "nan", "1.5", "1.0.2"])
def test_never_overwrite_unconfirmed_or_zero_gain(app, initial):
    async def run():
        app.audio.runner.levels["usb"] = initial
        async with app._transition(True):
            pass
        assert app.audio.fade.last_error and not app.audio.runner.transitions
        assert await app.audio.fade._read("all") is None
        assert await app.audio.fade._read("7") is None
        assert len(app.audio.runner.commands) == 1

    asyncio.run(run())


@pytest.mark.parametrize("removed", [True, False])
def test_format_reopens_by_uid_or_stays_paused(app, removed):
    async def run():
        audio = app.audio
        app.state.settings["hifi"]["mode"] = "direct"
        audio._unload_equalizer = AsyncMock()
        audio._set_clock_rate = AsyncMock()
        audio._apply_device_format = AsyncMock(return_value=("S16_LE", 48000, ""))
        audio.ensure_silent_sink = AsyncMock(return_value=100)

        async def refreshed(max_age):
            audio.devices = [UsbDac("other", 7, "usb", "Other DAC")]
            if not removed:
                audio.devices.append(UsbDac("one", 8, "replacement", "DAC"))
            return audio.devices

        async def pause():
            assert audio.runner.levels["usb"] == 0
            app.player.playing = False

        async def play():
            assert not removed and audio.runner.levels["replacement"] == 0
            app.player.playing = True
            return True

        async def move(sink, skip_eq=False):
            if not removed:
                assert sink == "replacement" and audio.runner.levels[sink] == 0
            return True

        audio.list_dacs = refreshed
        audio.move_streams = move
        app.player.pause = pause
        app.player.play = play
        await app.set_dac_format("S16_LE", 48000)
        assert not audio.fade.pending
        assert not any(name == "usb" and value for name, value, _ in audio.runner.transitions)
        assert not any(c[0] == "wpctl" and c[2] == "7" for c in audio.runner.commands)
        if removed:
            assert app.active_dac is None and not app.player.playing and app._silent_ready
            assert app.arbiter.interruption["reason"] == "dac"
        else:
            assert app.active_dac.node_id == 8 and app.player.playing
            assert audio.runner.transitions[-1] == ("replacement", 1., 0)
        await app.state.close()

    asyncio.run(run())


def test_failed_bt_mute_blocks_second_source(app):
    async def run():
        app.active_source = "bluetooth"
        app.bluetooth.devices = [{"connected": True}]
        app.bluetooth.transport_active = True
        app.player.playing = False
        app.player.play = AsyncMock()
        app._bt_mute_retry_at = 1.
        with pytest.raises(ApiError, match="приглушить Bluetooth"):
            await app.player_play()
        app.player.play.assert_not_awaited()
        assert app.audio.runner.levels["usb"] == .75

    asyncio.run(run())
