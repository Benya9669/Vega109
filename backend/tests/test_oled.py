import asyncio
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from vega import oled


FONTS = Path(__file__).resolve().parents[2] / "frontend/fonts"


def snapshot():
    return {"source":{"active":"nextcloud"}, "music":{}, "output":{"active":{"uid":"a"}},
            "volume":{"percent":37, "muted":False},
            "player":{"playing":True, "track":{"source":"smb","title":"Старая пластинка"},
                      "audio_info":{"format":"FLAC","sample_rate":44100},"position":55,"duration":110},
            "bluetooth":{"streaming":True,"codec":"aptx_hd","avrcp":{"position":1500,
                         "track":{"duration":3,"title":"Track"}}}}


def test_display_sources_and_idle():
    s = snapshot()
    frame = oled.describe(s)
    assert (frame.progress, frame.source, frame.quality)==(62, "SMB", "FLAC 44.1 кГц")
    s["source"]["active"] = "bluetooth"
    frame = oled.describe(s)
    assert (frame.title, frame.progress, frame.quality)==("Track",62,"aptX HD")
    s["music"] = {"active":"radio","label":"Станция"}
    assert oled.describe(s).title=="Станция"
    s["output"]["active"]=None
    assert oled.describe(s).artist=="USB-ЦАП"


def test_display_layout_and_page_order():
    image = oled.Renderer(FONTS).image(oled.describe(snapshot()), 3)
    assert image.size==(128,64) and any(oled.pages(image))
    image.paste(0,(0,0,128,64))
    for pos in [(0,0),(0,7),(1,8),(127,63)]:
        image.putpixel(pos,1)
    data = oled.pages(image)
    assert len(data)==1024 and (data[0], data[129], data[-1])==(129,1,128)


def test_dirty_pages_only_and_no_unrequested_bus(monkeypatch):
    monkeypatch.delenv("VEGA_OLED_BUS", raising=False)
    assert oled.Display.configured(".") is None
    with pytest.raises(ValueError):
        oled.SSD1306(1,0x55,False)
    device=oled.SSD1306(1,0x3c,False)
    device.fd=42
    device.previous=bytes(1024)
    with patch.object(device,"write") as send:
        device.show(bytes(1024))
        send.assert_not_called()
        device.show(bytes(1023)+b"x")
        assert send.call_count==9
        assert send.call_args_list[0].args[0][-2:]==bytes([7,7])


def test_alignment_resumes_latest_track():
    pattern = oled.alignment_frame()
    for page in range(8):
        assert pattern[page*128] == pattern[page*128+127] == 255
    assert all(value & 1 for value in pattern[:128])
    assert all(value & 128 for value in pattern[-128:])

    async def run():
        device = Mock()
        display = oled.Display(device,FONTS)
        assert not display.align()
        display.current = oled.describe(snapshot())
        display.status = "asleep"
        assert display.align()
        display.task = asyncio.create_task(display.run())
        try:
            for _ in range(100):
                if device.show.called:
                    break
                await asyncio.sleep(.01)
            device.show.assert_called_with(pattern)
            display.align_until = 0
            next_track = snapshot()
            next_track["player"]["track"]["title"] = "Новый трек"
            display.update(next_track)
            for _ in range(180):
                if device.show.call_count >= 2:
                    break
                await asyncio.sleep(.01)
            assert device.show.call_count >= 2
            assert device.show.call_args.args[0] != pattern
            assert display.current.title == "Новый трек"
        finally:
            await display.stop()
    asyncio.run(run())


def test_failure_cannot_stop_audio_or_hang_shutdown():
    async def run():
        device=Mock()
        device.show.side_effect=OSError("unplugged")
        display=oled.Display(device,FONTS)
        display.update(snapshot())
        for _ in range(100):
            if display.status=="offline":
                break
            await asyncio.sleep(.01)
        assert display.status=="offline"
        await asyncio.wait_for(display.stop(),2)
        assert device.show.call_count==1
    asyncio.run(run())
