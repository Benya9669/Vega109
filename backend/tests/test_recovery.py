import asyncio
import time
from unittest.mock import AsyncMock, Mock

import pytest

from vega.app import AppConfig, VegaApp
from vega.model import Track, UsbDac
from vega.streaming import chunks


class Part:
    def __init__(self, data, start=0, tag="same"):
        self.status = 206
        self.content = self
        self.data = data
        self.headers = {"ETag": tag, "Content-Range": f"bytes {start}-7/10"}
        self.content_length = 8 - start
        self.release = Mock()

    async def iter_chunked(self, size):
        yield self.data
        if len(self.data) != self.content_length:
            raise ConnectionResetError()


def test_preserve_partial_range(monkeypatch):
    async def run():
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        initial = Part(b"23", 2)
        last = Part(b"4567", 4)
        client = Mock(open_stream=AsyncMock(return_value=last))
        assert b"".join([data async for data in chunks(client, "song", initial)]) == b"234567"
        client.open_stream.assert_awaited_once_with("song", "bytes=4-7")
        last.release.assert_called()
        for bad in (Part(b"4567", 4, "changed"), Part(b"234567", 2)):
            client.open_stream.return_value = bad
            with pytest.raises(ConnectionError):
                async for _ in chunks(client, "song", initial):
                    pass
            bad.release.assert_called()
    asyncio.run(run())


def test_retry_retains_position_and_is_bounded(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        p = app.player
        p.queue = [Track("a", "A")]
        p.playing = p.wanted_playing = p.loaded = True
        p.position = 19
        await p._handle_end_file({"reason": "error"})
        assert p.retry_at
        p._load_current = AsyncMock(return_value=False)
        for _ in range(3):
            assert p.retry_at
            p.retry_at = time.monotonic() - 1
            await p.retry_stream()
            p._load_current.assert_awaited_with(autoplay=True, start=19)
        assert not p.retry_at
        p.cancel_retry()
        p._defer_retry()
        await p.pause()
        assert not p.retry_at
        await app.state.close()
    asyncio.run(run())


def test_stalled_dac_and_failed_services(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.audio.runner.run = AsyncMock(side_effect=[
            (3, "active\nactive\nfailed\n", ""), (0, "", "")])
        await app.audio.recover_services()
        assert app.audio.runner.run.await_args.args[0][-2:] == ["start", "wireplumber"]
        app.bluetooth.devices = [{"address": "test", "connected": True, "trusted": True, "paired": True}]
        app.bluetooth.transport_active = True
        app.active_dac = UsbDac("dac", 7, "usb", "DAC", state="suspended")
        app.audio.route_ready = True
        app.audio.bluetooth_nodes = {22: ("1", "running")}
        app.audio._graph_payload = []
        app.audio._graph_at = time.monotonic()
        app.output_watchdog.missing_since = time.monotonic() - 13
        app.state.settings["bt_recovery"] = True
        app._repair_bt_output = AsyncMock()
        app._check_bluetooth(app.bluetooth.snapshot(), "bluetooth")
        await app._bt_recovery_task
        app._repair_bt_output.assert_awaited_once()
        app.active_dac.state = "running"
        app._check_bluetooth(app.bluetooth.snapshot(), "bluetooth")
        assert not app._bt_fault
        await app.state.close()
    asyncio.run(run())


@pytest.mark.parametrize("event", ["paused", "stopped", "zero", "new_dac", "new_node", "new_phone"])
@pytest.mark.parametrize("fault", ["missing", "suspended"])
def test_bt_watchdog_restarts_observation_after_change(tmp_path, event, fault):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.bluetooth.devices = [{"address": "A", "connected": True, "trusted": True, "paired": True}]
        app.bluetooth.transport_active = True
        app.active_dac = UsbDac("one", 7, "usb", "DAC", state="suspended")
        app.active_source = "bluetooth"
        app.audio.route_ready = True
        app.audio.bluetooth_nodes = {22: ("1", "running")} if fault == "suspended" else {}
        app.audio._graph_payload = []
        app.audio._graph_at = time.monotonic() - 13
        app.state.settings["bt_recovery"] = True
        app._repair_bt_output = AsyncMock()
        app._restore_bt = AsyncMock()
        app._check_bluetooth(app.bluetooth.snapshot(), "bluetooth")
        watch = app.output_watchdog if fault == "suspended" else app.watchdog
        assert watch.missing_since is not None
        watch.missing_since -= 13
        if event == "zero":
            app.state.settings["volume"] = 0
        elif event in ("paused", "stopped"):
            app.bluetooth.player = {"status": event}
        elif event == "new_phone":
            app.bluetooth.devices[0]["address"] = "B"
        elif event == "new_node":
            app.active_dac.node_id = 8
        else:
            app.active_dac.uid = "two"
        app.audio._graph_at = time.monotonic()
        app._check_bluetooth(app.bluetooth.snapshot(), "bluetooth")
        await asyncio.sleep(0)
        await app.state.close()
        assert not app._bt_fault
        app._repair_bt_output.assert_not_awaited()
        app._restore_bt.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize("streams,ready", [
    ("18\t45\t1\tPipeWire", False),  # still on the previous output
    ("18\t29\t1\tPipeWire", True),   # moved automatically
    ("19\t45\t1\tPipeWire", True),   # original stream ended
    ("invalid", False),
    (None, False),                     # recheck unavailable
])
def test_output_rechecks_failed_move(tmp_path, streams, ready):
    async def run():
        audio = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), ".")).audio
        dac = UsbDac("one", 7, "usb", "DAC")
        audio.fade.hold = AsyncMock()
        audio._unload_equalizer = AsyncMock()
        audio._set_clock_rate = AsyncMock()
        audio._apply_device_format = AsyncMock(return_value=("S16LE", 48000, None))
        audio._load_equalizer = AsyncMock(return_value=False)
        audio.list_dacs = AsyncMock(return_value=[dac])
        audio.apply_volume = AsyncMock()
        replies = {
            ("wpctl", "set-default", "7"): (0, "", ""),
            ("pactl", "list", "sink-inputs"): (0, 'Sink Input #18\n application.name = "Bluetooth"', ""),
            ("pactl", "move-sink-input", "18", "usb"): (1, "", "failed"),
            ("pactl", "list", "short", "sink-inputs"): (int(streams is None), streams or "", ""),
            ("pactl", "list", "short", "sinks"): (0, "29\tusb\tPipeWire\n45\tother\tPipeWire", ""),
        }
        audio.runner.run = AsyncMock(side_effect=lambda cmd, **kw: replies[tuple(cmd)])
        info = await audio.configure_output(dac, [], "auto", 0)
        assert info["route_ready"] is ready
        replies[("pactl", "move-sink-input", "18", "usb")] = (0, "", "")
        audio.runner.run.reset_mock()
        assert await audio.move_streams("usb")
        assert audio.runner.run.await_count == 2
        replies[("pactl", "list", "sink-inputs")] = (1, "", "failed")
        assert not await audio.move_streams("usb")
    asyncio.run(run())


def test_dac_unplug_replug_preserves_position_without_autoplay(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.notify = Mock()
        app.audio.list_bluez_nodes = AsyncMock(return_value=[])
        app.audio.set_bluetooth_muted = AsyncMock(return_value=True)
        app.audio.configure_output = AsyncMock(wraps=app.audio.configure_output)
        app.audio.fade.hold = AsyncMock()
        app.audio._unload_equalizer = AsyncMock()
        app.audio._set_clock_rate = AsyncMock()
        app.audio._apply_device_format = AsyncMock(return_value=("S16LE", 48000, None))
        app.audio._load_equalizer = AsyncMock(return_value=False)
        app.audio.ensure_silent_sink = AsyncMock(return_value=100)
        app.audio.runner.run = AsyncMock(return_value=(0, "", ""))
        app.audio.apply_volume = AsyncMock()
        app.audio.move_streams = AsyncMock(return_value=True)
        app.active_dac = UsbDac("one", 7, "usb", "DAC")
        replaced = UsbDac("one", 23, "usb-2", "DAC", alsa_card="2")
        reopened = UsbDac("one", 28, "usb-3", "DAC", alsa_card="3")
        app.state.output.update(mode="pinned", preferred_uid="one")
        app.audio.list_dacs = AsyncMock(side_effect=[[], [replaced], [reopened], [reopened]])
        app.player.mpv = Mock(set_property=AsyncMock())
        app.player.queue = [Track(id="track", title="Music", source="nextcloud")]
        app.player.index = 0
        app.player.position = 78.25
        app.player.playing = app.player.loaded = app.player.wanted_playing = True
        app.player.play = AsyncMock()
        await app.on_audio_refresh()
        assert app.active_dac is None and app._silent_ready
        assert app.audio.configure_output.await_args.args[0] is None
        app.audio.move_streams.assert_awaited_with("vega_silent", skip_eq=False)
        app.audio.set_bluetooth_muted.assert_awaited_with(True, [])
        app.player.mpv.set_property.assert_awaited_with("pause", True)
        assert not app.player.playing and app.state.player["position"] == 78.25
        assert app.arbiter.interruption["reason"] == "dac"
        await app.on_audio_refresh()
        assert app.active_dac.uid == "one" and not app._silent_ready
        assert app.active_dac.node_id == 28 and app.active_dac.alsa_card == "3"
        app.audio.apply_volume.assert_awaited_with(28)
        app.audio.move_streams.assert_awaited_with("usb-3", skip_eq=False)
        await app.on_audio_refresh()
        assert app.audio.configure_output.await_count == 2
        assert app.audio.configure_output.await_args.args[0] is replaced
        assert app.player.current.id == "track" and app.player.position == 78.25
        app.player.play.assert_not_awaited()
        await app.state.close()
    asyncio.run(run())


@pytest.mark.parametrize("pause_before_retry", [False, True])
def test_bt_retry_rechecks_live_state_before_disconnect(tmp_path, pause_before_retry):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.bluetooth.devices = [{"address": "A", "connected": True, "trusted": True, "paired": True}]
        app.active_dac = UsbDac("one", 7, "usb", "DAC")
        app.active_source = "bluetooth"
        app.audio.route_ready = app.bluetooth.transport_active = True
        app.audio._graph_at = time.monotonic()
        app.audio._graph_payload = []
        app.state.settings["bt_recovery"] = True
        app.watchdog.missing_since = time.monotonic() - 13
        app.bluetooth.disconnect = AsyncMock(return_value=False)
        app._check_bluetooth(app.bluetooth.snapshot(), "bluetooth")
        if pause_before_retry:
            app.bluetooth.player = {"status": "paused"}
        await app._bt_recovery_task
        if pause_before_retry:
            app.bluetooth.disconnect.assert_not_awaited()
        else:
            app.bluetooth.disconnect.assert_awaited_once_with("A")
        await app.state.close()
    asyncio.run(run())


@pytest.mark.parametrize("name,ready", [("vega_eq",True), ("usb",False), (None,False)])
def test_eq_route_rejects_reused_graph_id(tmp_path, name, ready):
    async def run():
        import json
        audio = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), ".")).audio
        audio.eq_active = audio.route_ready = True
        audio.eq_node_id = 39
        nodes = [] if not name else [{"id":39, "type":"PipeWire:Interface:Node",
                                      "info":{"props":{"node.name":name}}}]
        audio.runner.run = AsyncMock(return_value=(0,json.dumps(nodes),""))
        await audio._graph()
        audio.runner.run.assert_awaited_once()
        assert audio.route_ready is ready and audio.eq_active is ready
    asyncio.run(run())


@pytest.mark.parametrize("gain,mute,ready", [(1,0,False),(0,1,False),(0,0,True)])
def test_reconnected_dac_must_accept_gain_before_unmute(tmp_path, gain, mute, ready):
    async def run():
        audio = VegaApp(AppConfig(str(tmp_path), str(tmp_path/"cache"), ".")).audio
        audio.active = UsbDac("one",7,"usb","DAC")
        audio.route_ready = True
        audio.runner.run = AsyncMock(side_effect=[(1,"",""),(gain,"",""),(mute,"","")])
        assert await audio.apply_volume() is ready
        assert audio.route_ready is ready
        assert audio.runner.run.await_args.args[0] == ["wpctl","set-mute","7","1" if gain else "0"]
    asyncio.run(run())

def test_a2dp_wrong_output_requires_two_graphs_and_repairs_without_disconnect(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.active_dac = UsbDac("dac", 7, "usb", "DAC", state="running")
        app.audio.route_ready = True
        app.state.settings["bt_recovery"] = True
        app.bluetooth.devices = [{"address":"phone","paired":True,"trusted":True,"connected":True}]
        app.bluetooth.transport_active = True
        app.audio.bluetooth_nodes = {22: ("1","running")}
        def node(i, role):
            return {"id":i,"type":"PipeWire:Interface:Node","info":{"props":{"media.class":role}}}
        link = {"state":"active","input-node-id":8,"output-node-id":22}
        app.audio._graph_payload = [node(7,"Audio/Sink"),node(8,"Audio/Sink"),node(22,"Stream/Output/Audio"),
                                    {"type":"PipeWire:Interface:Link","info":link}]
        app.audio._graph_at = time.monotonic()-13
        app._repair_bt_output = AsyncMock()
        snap = app.bluetooth.snapshot()
        app._check_bluetooth(snap,"bluetooth")
        app.link_watchdog.missing_since = time.monotonic()-13
        app._check_bluetooth(snap,"bluetooth")
        assert not app._bt_fault
        app.audio._graph_at = time.monotonic()
        app._check_bluetooth(snap,"bluetooth")
        assert app.watchdog.last_state == "wrong_output"
        await app._bt_recovery_task
        app._repair_bt_output.assert_awaited_once()
        app.audio.eq_active, app.audio.eq_node_id = True,8
        app._check_bluetooth(snap,"bluetooth")
        assert not app._bt_fault and app.bluetooth_snapshot()["output_link"] == "linked"
        app.audio._graph_at -= 25
        assert app.bluetooth_snapshot()["output_link"] == "unknown"
        await app.state.close()
    asyncio.run(run())

def test_late_bluez_startup_is_nonblocking_and_respects_cancellation(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path),str(tmp_path/"cache"),"."))
        pending = asyncio.Event()
        app.bluetooth.refresh = AsyncMock(side_effect=pending.wait)
        await asyncio.wait_for(app.bluetooth.start(),1)
        await asyncio.sleep(0)
        app.bluetooth.refresh.assert_awaited_once()
        app.state.settings["bt_startup"] = "A"
        app._bt_startup_at = time.monotonic()-1
        app._check_bluetooth(app.bluetooth.snapshot(),"nextcloud")
        assert app._bt_startup_at > time.monotonic()
        app._cancel_bt_retry()
        app.bluetooth.devices = [{"address":"A","connected":False,"paired":True,"trusted":True}]
        app._restore_bt = AsyncMock()
        app._check_bluetooth(app.bluetooth.snapshot(),"nextcloud")
        assert app._bt_recovery_task is None
        app._bt_startup_at = time.monotonic()-1
        app._check_bluetooth(app.bluetooth.snapshot(),"nextcloud")
        await app._bt_recovery_task
        app._restore_bt.assert_awaited_once()
        await app.bluetooth.stop()
        await app.state.close()
    asyncio.run(run())
