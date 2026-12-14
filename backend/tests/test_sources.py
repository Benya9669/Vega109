from __future__ import annotations

import asyncio
import json

from vega.app import AppConfig, VegaApp
from vega.model import UsbDac
from vega.sources import ArbitrationInput, SourceArbiter


def inp(**overrides):
    base = dict(
        mode="auto",
        dac_present=True,
        bt_connected=True,
        bt_streaming=False,
        nc_playing=False,
        nc_has_queue=True,
        auto_resume=True,
        now=1000.0,
        nc_track_id="track-1",
        nc_position=42.0,
        nc_index=0,
    )
    base.update(overrides)
    return ArbitrationInput(**base)


def test_bt_connect_without_stream_does_not_interrupt_nextcloud():
    arb = SourceArbiter()
    actions = arb.tick(inp(nc_playing=True, bt_streaming=False))
    assert actions.active == "nextcloud"
    assert actions.pause_nc is False
    assert actions.mute_bt is True
    assert arb.interruption is None


def test_bt_stream_pauses_nextcloud_and_records_position():
    arb = SourceArbiter()
    actions = arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000))
    assert actions.pause_nc is True
    assert actions.active == "bluetooth"
    assert actions.mute_bt is False
    assert arb.interruption["reason"] == "bluetooth"
    assert arb.interruption["position"] == 42.0
    assert arb.interruption["track_id"] == "track-1"


def test_short_gap_between_bt_tracks_is_debounced():
    arb = SourceArbiter()
    arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000))
    actions = arb.tick(inp(nc_playing=False, bt_streaming=False, now=1002))
    assert actions.active == "nextcloud"
    assert actions.mute_bt is True
    actions = arb.tick(inp(nc_playing=False, bt_streaming=True, now=1004))
    assert actions.active == "bluetooth"
    assert actions.resume_nc is False
    # The stream resumed before the grace period, so Nextcloud remains paused
    # until the user asks for it or another stream ends.
    assert arb.interruption is not None


def test_bt_stop_after_grace_auto_resumes_only_interrupted_playback():
    arb = SourceArbiter()
    arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000))
    arb.tick(inp(nc_playing=False, bt_streaming=False, now=1001))
    actions = arb.tick(inp(nc_playing=False, bt_streaming=False, now=1009))
    assert actions.active == "nextcloud"
    assert actions.resume_nc is True


def test_auto_resume_disabled_leaves_continue_available():
    arb = SourceArbiter()
    arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000, auto_resume=False))
    arb.tick(inp(nc_playing=False, bt_streaming=False, now=1001, auto_resume=False))
    actions = arb.tick(inp(nc_playing=False, bt_streaming=False, now=1009, auto_resume=False))
    assert actions.active == "nextcloud"
    assert actions.resume_nc is False
    assert arb.should_show_continue(nc_playing=False) is True


def test_user_play_during_bt_holds_nextcloud_and_mutes_phone():
    arb = SourceArbiter()
    arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000))
    arb.user_play_nextcloud()
    actions = arb.tick(inp(nc_playing=True, bt_streaming=True, now=1002))
    assert actions.active == "nextcloud"
    assert actions.mute_bt is True
    assert actions.pause_nc is False


def test_user_mode_has_priority_and_bluetooth_mode_pauses_nextcloud():
    arb = SourceArbiter()
    arb.set_mode("bluetooth")
    actions = arb.tick(inp(mode="bluetooth", nc_playing=True, bt_streaming=True))
    assert actions.pause_nc is True
    assert actions.active == "bluetooth"
    assert actions.mute_bt is False


def test_no_dac_pauses_and_mutes_everything_but_keeps_bt_connection():
    arb = SourceArbiter()
    actions = arb.tick(inp(dac_present=False, nc_playing=True, bt_streaming=True))
    assert actions.active == "none"
    assert actions.pause_nc is True
    assert actions.mute_bt is True
    assert arb.interruption["reason"] == "dac"


def test_dac_return_restores_route_but_does_not_auto_play_nextcloud():
    arb = SourceArbiter()
    arb.tick(inp(dac_present=False, nc_playing=True, bt_streaming=False, now=1000))
    actions = arb.tick(inp(dac_present=True, nc_playing=False, bt_streaming=False, now=1001))
    assert actions.active == "nextcloud"
    assert actions.resume_nc is False
    assert arb.should_show_continue(nc_playing=False)


def test_user_play_hold_survives_a_short_phone_gap():
    arb = SourceArbiter()
    arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000))
    arb.user_play_nextcloud()
    arb.tick(inp(nc_playing=True, bt_streaming=True, now=1001))
    # Phone pauses briefly between tracks, then resumes.
    arb.tick(inp(nc_playing=True, bt_streaming=False, now=1002))
    actions = arb.tick(inp(nc_playing=True, bt_streaming=True, now=1003))
    assert actions.active == "nextcloud"
    assert actions.mute_bt is True


def test_play_while_bluetooth_idle_does_not_block_a_later_session():
    arb = SourceArbiter()
    arb.user_play_nextcloud()
    arb.tick(inp(nc_playing=True, now=1000))
    arb.tick(inp(nc_playing=True, now=1008))
    actions = arb.tick(inp(nc_playing=True, bt_streaming=True, now=1010))
    assert actions.pause_nc
    assert not actions.mute_bt


def test_rapid_source_events_do_not_ping_pong():
    arb = SourceArbiter()
    arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000))
    # A user explicitly returns to Nextcloud while the phone remains connected.
    arb.user_play_nextcloud()
    for t in range(1, 8):
        actions = arb.tick(inp(nc_playing=True, bt_streaming=True, now=1000 + t, auto_resume=True))
        assert actions.active == "nextcloud"
    # Phone stream ends. Playback is already Nextcloud's; no resume needs to fire.
    actions = arb.tick(inp(nc_playing=True, bt_streaming=False, now=1010))
    assert actions.resume_nc is False


class BluetoothRunner:
    def __init__(self):
        self.graph = []
        self.dumps = 0
        self.commands = []
        self.fail = False

    def stream(self, serial):
        self.graph = [{
            "id": 31, "type": "PipeWire:Interface:Node",
            "info": {"state": "running", "props": {
                "media.class": "Stream/Output/Audio", "api.bluez5.profile": "a2dp-source",
                "api.bluez5.codec": "sbc", "object.serial": serial,
            }},
        }]

    async def run(self, args, timeout):
        if args == ["pw-dump"]:
            self.dumps += 1
            return 0, json.dumps(self.graph), ""
        assert args[:2] == ["wpctl", "set-mute"]
        self.commands.append(args[2:])
        return (1, "", "node unavailable") if self.fail else (0, "", "")


def bt_app(tmp_path):
    app = VegaApp(AppConfig(str(tmp_path / "state"), str(tmp_path / "cache"), str(tmp_path)))
    app.active_dac = UsbDac("dac", 7, "usb", "DAC")
    app.bluetooth.devices = [{"connected": True}]
    app.bluetooth.transport_active = True
    app.audio.route_ready = True
    app.audio.runner = BluetoothRunner()
    return app


def test_bt_stream_waits_for_confirmed_output(tmp_path):
    async def run():
        app = bt_app(tmp_path)
        app.audio.runner.stream(101)
        app.audio.route_ready = False
        await app._source_tick()
        assert app.active_source == "none"
        assert app.audio.runner.commands == [["31", "1"]]
        app.audio.route_ready = True
        await app._source_tick()
        assert app.active_source == "bluetooth"
        assert app.audio.runner.commands[-1] == ["31", "0"]
    asyncio.run(run())


def test_remote_seek_notifies_without_changing_route(tmp_path):
    async def run():
        app = bt_app(tmp_path)
        app.audio.runner.stream(101)
        app.bluetooth._update_player("/player", {"status": "playing", "position": 30000})
        await app._source_tick()
        app._dirty.clear()
        await app._source_tick()
        assert not app._dirty.is_set()
        app.bluetooth._update_player("/player", {"status": "playing", "position": 0})
        await app._source_tick()
        assert app._dirty.is_set()
        assert app.active_source == "bluetooth"
        assert app.audio.runner.commands == [["31", "0"]]

    asyncio.run(run())


def test_active_transport_survives_stale_avrcp_pause_and_respects_user(tmp_path):
    async def run():
        app = bt_app(tmp_path)
        runner = app.audio.runner
        runner.stream(101)
        app.bluetooth.player = {"status": "playing"}
        await app._source_tick()
        app.bluetooth.player = {"status": "paused"}
        await app._source_tick()
        assert app.active_source == "bluetooth"
        assert runner.commands == [["31", "0"]]
        app.state.settings["source_mode"] = "nextcloud"
        await app._source_tick()
        assert app.active_source == "nextcloud"
        assert runner.commands[-1] == ["31", "1"]
        app.bluetooth.transport_active = False
        assert not app._bluetooth_streaming()
        app.bluetooth.player = None
        assert app._bluetooth_streaming()
        app.bluetooth.devices = []
        assert not app._bluetooth_streaming()

    asyncio.run(run())


def test_bluetooth_late_and_replaced_nodes_get_current_mute_once(tmp_path):
    async def run():
        app = bt_app(tmp_path)
        runner = app.audio.runner
        await app._source_tick()
        assert not runner.commands
        for serial in (101, 102, 102):
            runner.stream(serial)
            await app.audio.list_dacs()
            await app._source_tick()
        assert runner.commands == [["31", "0"], ["31", "0"]]
        assert runner.dumps == 4
        app.active_dac = None
        await app._source_tick()
        runner.stream(103)
        await app.audio.list_dacs()
        await app._source_tick()
        assert runner.commands[-2:] == [["31", "1"], ["31", "1"]]

    asyncio.run(run())


def test_bluetooth_mute_failure_is_retried_without_event_loop(tmp_path):
    async def run():
        app = bt_app(tmp_path)
        runner = app.audio.runner
        runner.stream(101)
        runner.fail = True
        await app._source_tick()
        await app._source_tick()
        assert runner.commands == [["31", "0"]]
        assert app._bt_mute_retry_at > 0
        app._bt_mute_retry_at = -1
        runner.fail = False
        await app._source_tick()
        await app._source_tick()
        assert runner.commands == [["31", "0"], ["31", "0"]]
        assert not app._bt_mute_retry_at

    asyncio.run(run())
