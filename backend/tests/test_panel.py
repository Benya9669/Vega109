import asyncio
import json
from pathlib import Path
import runpy
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image
import pytest

from vega import integration
from vega.app import ApiError

ROOT = Path(__file__).resolve().parents[2]


def module(name):
    return SimpleNamespace(**runpy.run_path(str(ROOT / "packaging" / (name+".py"))))


panel = module("panel")
tft = module("vega_tft")
mqtt = module("vega_mqtt")


def test_physical_sources_share_arbitration():
    async def verify():
        app = SimpleNamespace(inputs=SimpleNamespace(kind=""), set_source_mode=AsyncMock(),
                              music_command=AsyncMock(), set_volume=AsyncMock(),
                              state=SimpleNamespace(settings={"stations": [{"id": "first"}], "muted": False}))
        for mode in panel.SOURCES[:3]:
            await integration.command(app, panel.command(mode))
            app.set_source_mode.assert_awaited_with(mode)
        for mode in panel.SOURCES[3:]:
            await integration.command(app, panel.command(mode))
            app.music_command.assert_awaited_with({"action": "start", "kind": mode,
                                                  "id": "first" if mode == "radio" else None})
        await integration.command(app, panel.command("toggle_mute"))
        app.set_volume.assert_awaited_once_with(muted=True)
        with pytest.raises(ApiError):
            await integration.command(app, {"action": "source", "value": "url"})
    asyncio.run(verify())


def test_status_is_current_and_limited():
    s = dict(source=dict(active="nextcloud", mode="auto"),
             music=dict(active=""), bluetooth=dict(streaming=True, codec="ldac",
             avrcp=dict(position=4100, track=dict(title="BT", duration=8, cover_art="secret-id"))),
             player=dict(playing=True, position=5, duration=20, track=dict(title="A", source="usb")),
             output=dict(active={"state": "running"}), volume=dict(max=70, percent=30, effective=25, muted=False))
    assert integration.status(s)["input"] == "usb"
    assert not integration.status(s)["amp_request"]
    assert integration.status(s, route_ready=True)["amp_request"]
    s["source"]["active"] = "bluetooth"
    info = integration.status(s, route_ready=True)
    assert (info["position"], info["duration"], info["codec"]) == (4.1,8,"ldac")
    assert "secret-id" not in json.dumps(info)
    s["volume"]["effective"] = 0
    assert not integration.status(s, route_ready=True)["amp_request"]
    s["volume"]["effective"] = 25
    s["music"].update(active="airplay", label="AirPlay")
    s["output"]["active"]["state"] = "idle"
    info = integration.status(s, route_ready=True)
    assert not info["amp_request"] and not info["art"] and info["position"] is None
    assert info["input"] == info["mode"] == "airplay"


@pytest.mark.parametrize("args", ["--chip c --amp 2 --led playing 2", "--chip c --amp -1",
                                  "--touch /dev/input/event1", "--chip c --source bad 1",
                                  "--chip c --amp 1 --amp-delay 0", "--tft /tmp/test"])
def test_invalid_pins_and_devices(args):
    with pytest.raises(SystemExit):
        panel.options(args.split())


def test_remote_repeat_and_amp_shutdown():
    controls = panel.Controls({}, [], 0)
    assert controls.press(2, "next", 2) == {"action":"next"}
    assert controls.press(2, "next", 2.01) is None
    assert controls.press(2, "next", 3, repeat=True) is None
    assert controls.press(3, "down", 3, repeat=True)["value"] == -1
    lights = panel.Indicators({"library": 1, "offline": 2}, 3, 10)
    playing = dict(source="nextcloud", playing=True, amp_request=True,
                   output=True, volume=23, muted=False)
    assert lights.pins(None, 1) == {1:False, 2:True, 3:False}
    assert lights.pins(playing, 2) == {1:True, 2:False, 3:True}
    paused = dict(playing, playing=False, amp_request=False)
    assert lights.pins(paused, 11)[3] and not lights.pins(paused, 12)[3]
    for failed in [None, dict(playing, output=False), dict(playing, amp_request=None), dict(playing, route_fault=True)]:
        assert lights.pins(playing, 14)[3]
        assert not lights.pins(failed, 15)[3]


def test_fbdev_layout_and_color_channels():
    fixed = struct.pack("@16sLIIIIHHHI",b"tft",0,672*240,0,0,2,0,0,0,672)
    var = struct.pack("=17I",320,240,320,240,0,0,16,0,11,5,0,5,6,0,0,5,0)
    assert tft.geometry(fixed,var) == (320,240,16,672)
    with pytest.raises(ValueError):
        tft.geometry(fixed, bytes(len(var)))
    rgb = Image.new("RGB",(3,1))
    rgb.putdata([(255,0,0),(0,255,0),(0,0,255)])
    assert tft.pixels(rgb,16) == struct.pack("<3H",0xf800,0x07e0,0x001f)
    assert tft.pixels(rgb,32) == struct.pack("<3I",0xffff0000,0xff00ff00,0xff0000ff)
    for w,h in [(240,240),(320,240),(480,320)]:
        renderer=tft.Renderer(w,h)
        assert renderer.image(None).size == (w,h)
        assert renderer.image({"title":"д"*400, "output":True}, rgb).size == (w,h)


def test_discovery_modes_and_mqtt_validation():
    assert mqtt.options(["--node","one","--broker","example.local"]).tls
    configs=mqtt.discovery("one",False)
    assert sum(bool(v) for v in configs.values()) == 8
    assert all("command_topic" not in v for v in configs.values())
    assert len({json.loads(v)["unique_id"] for v in mqtt.discovery("one",True).values()}) == 15
    assert mqtt.parse_command("mode","Радио".encode()) == {"action":"source","value":"radio"}
    assert mqtt.parse_command("volume",b"52.0") == {"action":"volume","value":52}
    for topic, payload in [("raw",b"pause"),("mode",b"file"),("volume",b"NaN"),
                           ("volume",b"110"), ("muted",b"1"), ("next",b"PRESS"*20)]:
        assert mqtt.parse_command(topic,payload) is None
    bridge=mqtt.Bridge(None,SimpleNamespace(node="one",control=True),None)
    bridge.online=True
    msg=SimpleNamespace(topic="vega/one/set/play",payload=b"PRESS",retain=True)
    bridge.message(None,None,msg)
    assert bridge.actions.empty()
    msg.retain=False
    bridge.message(None,None,msg)
    assert bridge.actions.get_nowait()[-1]=={"action":"play"}
