import asyncio
import math
import struct
import time
from unittest.mock import AsyncMock

from vega.app import AppConfig, VegaApp
from vega.collection import Collection
from vega.health import BluetoothWatchdog
from vega.meter import BLOCK, RATE, OutputMeter, analyse
from vega.model import Track, UsbDac


def test_meter_measures_channels_silence_and_frequency():
    samples = [int(16384 * math.sin(2 * math.pi * 1000 * n / RATE)) for n in range(BLOCK)]
    frame = analyse(b"".join(struct.pack("<hh", x, 0) for x in samples))
    assert frame["peaks"] == [-6.0, -72.0]
    assert frame["bands"].index(max(frame["bands"])) == 6
    assert analyse(bytes(BLOCK * 4))["peaks"] == [-72.0, -72.0]
    assert analyse(struct.pack("<hh", 0, -32768) * BLOCK)["peaks"] == [-72, 0]


def test_pcm_stall_needs_fresh_graph_and_same_device(monkeypatch, tmp_path):
    from vega.health import PcmWatchdog, pcm_position

    status = tmp_path / "card2/pcm0p/sub0/status"
    status.parent.mkdir(parents=True)
    status.write_text("state: RUNNING\nhw_ptr      : 123\nappl_ptr    : 456\n")
    assert pcm_position("2", tmp_path)==123
    assert pcm_position("../2",tmp_path) is None
    another = tmp_path / "card2/pcm1p/sub0/status"
    another.parent.mkdir(parents=True)
    another.write_text("closed\n")
    assert pcm_position("2", tmp_path)==123
    another.write_text(status.read_text())
    assert pcm_position("2", tmp_path) is None
    pos = 123
    monkeypatch.setattr("vega.health.pcm_position", lambda card: pos)
    dac = UsbDac("one",1,"usb","DAC",alsa_card="2")
    watch = PcmWatchdog()
    for t in range(10,23,2):
        assert not watch.observe(dac,t,10)
    assert watch.observe(dac,24,24)
    pos = 124
    assert not watch.observe(dac,26,26)
    assert watch.state=="moving"
    assert not watch.observe(None,27,26)
    assert not watch.observe(dac,39,39)
    pos = None
    assert not watch.observe(dac,41,40)
    assert watch.state=="unknown"


def test_peak_hold_separate_channels(monkeypatch):
    stamp = 5
    monkeypatch.setattr("vega.meter.time.monotonic",lambda:stamp)
    meter=OutputMeter(lambda:None)
    meter.publish({"status":"live","peaks":[-4,-20]})
    stamp+=.2
    meter.publish({"status":"live","peaks":[-20,-2]})
    assert meter.held==[-4,-2]
    stamp+=1
    meter.publish({"status":"live","peaks":[-40,-50]})
    assert meter.held==[-40,-50]


def test_meter_shared_and_no_backlog():
    async def run():
        meter = OutputMeter(lambda: None)
        first = meter.subscribe()
        task = meter.task
        second = meter.subscribe()
        assert meter.task is task
        for seq in range(10):
            meter.publish({"seq": seq})
        assert first.get_nowait() == second.get_nowait() == {"seq": 9}
        meter.unsubscribe(first)
        meter.unsubscribe(second)
        await meter.close()
        assert task.done()

    asyncio.run(run())


def test_watchdog_requires_two_graphs_and_respects_pause():
    watchdog = BluetoothWatchdog()

    def observe(now, graph, eligible=True, running=False):
        return watchdog.observe(now=now, graph_at=graph, eligible=eligible, running=running)

    assert not observe(10, 10)
    assert not observe(22, 10)
    assert observe(25, 25)
    assert not observe(26, 25, running=True)
    assert not observe(27, 27)
    assert not observe(40, 40, eligible=False)
    assert not observe(55, 55)
    assert not observe(80, 56)


def test_collection_source_isolation_search_and_refresh(tmp_path):
    catalog = Collection(tmp_path / "songs.sqlite")
    scopes = ("a", "b")
    song = Track("same", "Ёжик", source="smb").to_json()
    catalog.save("a", [song], "toggle")
    catalog.save("b", [dict(song, source="nextcloud")], "played")
    catalog.save("a", [dict(song, id="removed")], generation=1)
    assert len(catalog.page(scopes, "all", "ЁЖ", 0)["items"]) == 3
    catalog.finish("a", 2)
    assert len(catalog.page(scopes, "all", "", 0)["items"]) == 2
    assert catalog.page(scopes, "history", "", 0)["items"][0]["source"] == "nextcloud"
    assert catalog.page(scopes, "favorites", "", 0)["items"][0]["source"] == "smb"
    assert not catalog.page(("c", "d"), "all", "", 0)["items"]
    catalog.save("a", [song], "toggle")
    assert not catalog.page(scopes, "favorites", "", 0)["items"]


def test_watchdog_recovers_only_trusted_stream_once(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.bluetooth.devices = [{"address": "test", "connected": True, "trusted": True, "paired": True}]
        app.bluetooth.transport_active = True
        app.active_dac = UsbDac("dac", 7, "usb", "DAC")
        app.audio.route_ready = True
        app.audio._graph_payload = []
        app.audio._graph_at = time.monotonic()
        app.watchdog.missing_since = time.monotonic() - 13
        snap = app.bluetooth.snapshot()
        app._restore_bt = AsyncMock()
        app._check_bluetooth(snap, "bluetooth")
        assert app._bt_fault and app._bt_recovery_task is None
        app.state.settings["bt_recovery"] = True
        app._check_bluetooth(snap, "bluetooth")
        await app._bt_recovery_task
        app._check_bluetooth(snap, "bluetooth")
        app._restore_bt.assert_awaited_once_with("test", True, 0)
        app._check_bluetooth(snap, "nextcloud")
        assert not app._bt_fault
        await app.state.close()

    asyncio.run(run())


def test_manual_disconnect_overrides_pending_reconnect(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.bluetooth.devices = [{"address": "test", "paired": True, "trusted": True, "connected": True}]
        app.active_source = "bluetooth"
        app.active_dac = UsbDac("dac", 7, "usb", "DAC")
        app.audio.route_ready = app.bluetooth.transport_active = True
        app.audio._graph_at = time.monotonic()
        app.audio._graph_payload = []
        app.state.settings["bt_recovery"] = True
        app._bt_observed_route = app._bt_watch_route(app.bluetooth.snapshot(), "bluetooth")
        app._bt_fault = True
        app.bluetooth.connect = AsyncMock()
        app._bluetooth_command = AsyncMock()

        async def disconnect(address):
            app.bluetooth.devices[0]["connected"] = False
            await app.bluetooth_action("disconnect", address)
            return True

        app.bluetooth.disconnect = AsyncMock(side_effect=disconnect)
        await app._restore_bt("test", True, 0)
        app.bluetooth.disconnect.assert_awaited_once()
        app.bluetooth.connect.assert_not_awaited()
        await app.state.close()

    asyncio.run(run())


def test_mpv_retry_respects_pause_and_missing_dac(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.active_source = "nextcloud"
        app.player.ensure_mpv = AsyncMock(return_value=True)
        app.player.play = AsyncMock()
        app.player.wanted_playing = True
        await app._maintain_player()
        await app._maintain_player()
        app.player.ensure_mpv.assert_awaited_once()
        app.active_dac = UsbDac("dac", 7, "usb", "DAC")
        app._mpv_retry = 0
        await app._maintain_player()
        app.player.play.assert_not_awaited()
        app._mpv_retry = 0
        app.player.wanted_playing = True
        await app._maintain_player()
        app.player.play.assert_awaited_once()
        await app.state.close()

    asyncio.run(run())


def test_sleep_timer_and_volume_cap(tmp_path):
    async def run():
        app = VegaApp(AppConfig(str(tmp_path), str(tmp_path / "cache"), "."))
        app.active_dac = UsbDac("dac", 7, "usb", "DAC")
        app.audio.apply_volume = AsyncMock()
        app.state.settings["max_volume"] = 55
        await app.set_volume(99)
        assert app.snapshot()["volume"]["percent"] == 55
        app.set_sleep_timer(30)
        app.set_sleep_timer(0)
        assert not app.sleep_until
        app.player.playing = True
        app.player.pause = AsyncMock()
        app.sleep_until = time.time() - 1
        await app._sleep_if_due()
        await app._sleep_if_due()
        app.player.pause.assert_awaited_once()
        app.active_source = "bluetooth"
        app.sleep_until = time.time() - 1
        await app._sleep_if_due()
        assert app.state.settings["muted"]
        await app.state.close()

    asyncio.run(run())
