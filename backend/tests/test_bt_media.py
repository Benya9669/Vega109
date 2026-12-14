import asyncio
import io
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from vega.bluetooth import parse_managed_objects
from vega.bt_art import CoverArt, MAX_BYTES, ObexClient, clean_thumbnail
from vega.bt_codec import CodecPolicy, has_decoder

ADDRESS = "11:22:33:44:55:66"
PEER = (ADDRESS, 4103, "/phone/player0")


def test_only_connected_paired_player_on_active_transport():
    device = {"Address": ADDRESS, "Paired": True, "Connected": True}
    player = {"ObexPort": 4103, "Track": {"Title": "Test", "ImgHandle": "0012345"}}
    objects = {
        "/other/player0": {"org.bluez.MediaPlayer1": {"Status": "playing"}},
        "/phone": {"org.bluez.Device1": device},
        "/phone/player0": {"org.bluez.MediaPlayer1": player},
        "/transport": {"org.bluez.MediaTransport1": {"Device": "/phone", "State": "active"}},
    }
    parsed = parse_managed_objects(objects)
    assert parsed["art_peer"] == PEER and parsed["art_handle"] == "0012345"
    assert "0012345" not in str(parsed["player"])
    player["Track"]["ImgHandle"] = "../test"
    assert not parse_managed_objects(objects)["art_handle"]
    for field in ("Paired", "Connected"):
        device[field] = False
        assert parse_managed_objects(objects)["art_peer"] is None
        device[field] = True


def png(width=200):
    image = io.BytesIO()
    Image.new("RGB", (width, 100)).save(image, format="PNG")
    return image.getvalue()


def test_obex_transfer_and_cleanup(monkeypatch, tmp_path):
    bus = Mock()
    monkeypatch.setitem(sys.modules, "dbus", SimpleNamespace(
        SessionBus=lambda private: bus, UInt16=int, Dictionary=lambda d, signature: d))
    calls = []

    def dbus_call(service, path, interface, name, signature, args, timeout):
        calls.append(name)
        if name == "CreateSession":
            assert args == (ADDRESS, {"Target": "bip-avrcp", "PSM": 4103})
            return "/session"
        if name == "GetThumbnail":
            assert path == "/session" and args[1] == "0012345"
            Path(args[0]).write_bytes(png())
            return "/transfer", {"Status": "active"}
        if name == "GetAll":
            return {"Status": "complete"}
        assert name == "RemoveSession"

    bus.call_blocking.side_effect = dbus_call
    client = ObexClient(tmp_path)
    client.open(*PEER[:2])
    data = client.thumbnail("0012345")
    client.close()
    assert Image.open(io.BytesIO(data)).format == "JPEG"
    assert calls == ["CreateSession", "GetThumbnail", "GetAll", "RemoveSession"]
    assert not list(tmp_path.iterdir())
    for bad in (b"not an image", b"x" * (MAX_BYTES + 1), png(1025)):
        with pytest.raises((ValueError, OSError)):
            clean_thumbnail(bad)


def test_late_cover_is_discarded_and_disconnect_clears_image():
    async def check():
        client = Mock()
        art = CoverArt(client)
        track = {"title": "first"}
        art.update(PEER, track, "")
        await art._task
        client.open.assert_called_once_with(*PEER[:2])
        client.thumbnail.assert_not_called()
        loop = asyncio.get_running_loop()
        second = {"title": "second"}

        def change_track(handle):
            loop.call_soon_threadsafe(art.update, PEER, second, "0000002")
            return b"old"

        client.thumbnail.side_effect = change_track
        art.update(PEER, track, "0000001")
        await art._task
        assert not art.cover_id
        client.thumbnail.side_effect = None
        client.thumbnail.return_value = b"new"
        art.update(PEER, second, "0000002")
        await art._task
        assert art.data == b"new" and art.cover_id.startswith("bt-art-")
        art.update(None, None, "")
        assert not art.cover_id and not art.data
        await art.stop()
    asyncio.run(check())


def test_ldac_encoder_alone_does_not_make_a_receiver(tmp_path):
    plugin = tmp_path / "libspa-codec-bluez5-ldac.so"
    plugin.write_bytes(b"ldacBT_encode")
    assert not has_decoder(plugin, "ldac")
    plugin.write_bytes(b"ldacBT_decode ldacBT_init_handle_decode")
    assert has_decoder(plugin, "ldac")


def test_codec_persistence_rejection_and_rollback(tmp_path):
    async def check():
        policy = CodecPolicy(tmp_path, None)
        policy.options = ["aptx_hd", "sbc"]
        policy._restart = AsyncMock(side_effect=[True, False, True, True])
        for invalid in ("aac", "sbc ]", ""):
            with pytest.raises(ValueError):
                await policy.apply(invalid)
        assert not policy.path.exists()
        await policy.apply("aptx_hd")
        assert b"[ aptx_hd sbc ]" in policy.path.read_bytes()
        assert CodecPolicy(tmp_path, None).selected == "aptx_hd"
        with pytest.raises(RuntimeError):
            await policy.apply("sbc")
        assert CodecPolicy(tmp_path, None).selected == policy.selected == "aptx_hd"
        await policy.apply("auto")
        assert CodecPolicy(tmp_path, None).selected == "auto"
        assert not policy.path.exists()
        assert policy._restart.await_count == 4
    asyncio.run(check())
