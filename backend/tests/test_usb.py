import asyncio
import runpy
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from vega import usb
from vega.app import ApiError, AppConfig, VegaApp
from vega.model import Track
from vega.smb import SmbError


def test_pinned_mount_rules():
    tool = runpy.run_path(str(Path(__file__).resolve().parents[2]/"scripts/vega-usb"))
    render = tool["render"]
    uuid = "1111-2222"
    assert usb.MARKER == tool["MARKER"] and usb.UNIT == tool["UNIT"] and usb.MOUNT == tool["MOUNT"]
    props = dict(ID_BUS="usb", ID_FS_UUID=uuid, ID_FS_USAGE="filesystem", ID_FS_TYPE="ext4")
    unit, rule = render(uuid, props, "test.device", 107, 108)
    assert "BindsTo=test.device" in unit and "noload" in unit and "What=/dev/disk/by-uuid/"+uuid in unit
    assert "ro,nodev,nosuid,noexec,nosymfollow" in unit and "SYSTEMD_WANTS" in rule
    assert 'ENV{ID_BUS}=="usb"' in rule and uuid in rule and usb.UNIT.name in rule
    for fs in ("exfat", "vfat", "ntfs"):
        unit, _ = render(uuid, dict(props, ID_FS_TYPE=fs), "test.device", 107, 108)
        assert "uid=107,gid=108" in unit and "noload" not in unit
    for bad in (dict(ID_BUS="mmc"),dict(ID_FS_UUID="9999"),dict(ID_FS_USAGE="raid"),dict(ID_FS_TYPE="auto")):
        with pytest.raises(ValueError):
            render(uuid, dict(props,**bad), "test.device", 107, 108)
    with pytest.raises(ValueError):
        render("../disk",dict(props, ID_FS_UUID="../disk"),"test.device",107,108)


def test_stop_refuses_unrelated_or_nested_mount():
    check = runpy.run_path(str(Path(__file__).resolve().parents[2]/"scripts/vega-usb"))["check_owner"]
    line = f"71 23 8:1 / {usb.MOUNT} ro,nosuid,nodev,noexec,nosymfollow - ext4 /dev/sda1 ro"
    check(usb.MARKER, [line], "8:1")
    for lines in ([line.replace("8:1", "8:2")], [line, line], [line.replace("ro,", "rw,")],
                  [line, line.replace(str(usb.MOUNT), str(usb.MOUNT)+"/nested")]):
        with pytest.raises(ValueError):
            check(usb.MARKER, lines, "8:1")


def test_refuse_unsafe_mounts():
    line = f"71 23 8:1 / {usb.MOUNT} ro,nosuid,nodev,noexec,nosymfollow - ext4 /dev/sda1 ro"
    assert usb.mount_id([line], "8:1") == "71"
    assert not usb.mount_id([line], "8:2")
    for option in usb.OPTIONS:
        assert not usb.mount_id([line.replace(option,"rw")], "8:1")
    assert not usb.mount_id([line,line], "8:1")
    assert not usb.mount_id([line.replace(" / ", " /folder ")], "8:1")
    assert not usb.mount_id([line,line.replace(str(usb.MOUNT), str(usb.MOUNT)+"/nested")], "8:1")


@pytest.mark.parametrize("event", [None, "eof", "error"])
def test_usb_playback_and_hotplug(tmp_path, monkeypatch, event):
    folder = tmp_path/"drive"/"Альбом"
    folder.mkdir(parents=True)
    file = folder/"01 #1.flac"
    file.write_bytes(b"test")
    (folder/".private.mp3").write_bytes(b"")
    Image.new("RGB",(96,96)).save(folder/"front.jpg")
    identity = ["drive-a", "7"]
    monkeypatch.setattr(usb, "MOUNT", folder.parent)
    monkeypatch.setattr(usb, "detect", lambda:tuple(identity))

    async def run():
        app = VegaApp(AppConfig(str(tmp_path/"data"), str(tmp_path/"cache"), "."))
        assert not app.usb.configured
        await app.check_usb()
        assert app.snapshot()["usb"]["mounted"]
        assert (await app.usb_browse(""))["dirs"][0]["name"] == folder.name
        data = await app.usb_browse(folder.name)
        assert len(data["tracks"]) == 1
        song = Track.from_json(data["tracks"][0])
        assert song.source == "usb" and song.id.startswith("usb:drive-a:")
        assert (await app.usb_tracks(0, 100))["items"][0]["id"] == song.id
        assert (await app.usb_tracks(1, 100))["items"] == []
        assert await app._stream_url(song) == file.as_uri()
        assert song.cover_art.startswith("usb-art-")
        assert (await app.cover(song.cover_art,96))[1] == "image/jpeg"
        for name in ("..", "/etc", ".hidden", "dir/../x", "bad\\path"):
            with pytest.raises(ApiError):
                await app.usb_browse(name)
        with pytest.raises(SmbError):
            await app._stream_url(Track(id="smb:01.flac",title="x",source="usb"))
        scopes = tuple(app.scope(k) for k in ("nextcloud","smb","usb"))
        await app._index_library("usb", scopes[-1])
        assert app.collection.page(scopes,"all","альбом",0)["items"][0]["source"]=="usb"
        player = app.player
        player.mpv = Mock(command=AsyncMock(), is_alive=Mock(return_value=True))
        player.queue = [song,Track(id="cloud",title="Cloud")]
        player.index = 0
        player.loaded = player.wanted_playing = player.playing = True
        player.position = 41.5
        identity[1] = ""
        if event:
            await player._handle_end_file({"reason": event})
        else:
            await app.check_usb()
        assert not player.loaded and not player.playing and player.current is song
        assert app.state.player["position"]==41.5 and len(player.queue)==2
        player.mpv.command.assert_awaited_once_with(["stop"], timeout=3)
        with pytest.raises(ApiError):
            await app.usb_tracks(0,10)
        identity[:] = ["drive-b","9"]
        await app.check_usb()
        with pytest.raises(SmbError):
            await app._stream_url(song)
        with pytest.raises(ApiError):
            await app.cover(song.cover_art,96)
        assert not app.collection.page((*scopes[:2],app.scope("usb")),"all","",0)["items"]
        identity[:] = ["drive-a","12"]
        await app.check_usb()
        assert await app._stream_url(song)==file.as_uri() and not player.playing
        player.index = 1
        player.loaded = player.playing = True
        player._queued = (song,file.as_uri(),17)
        identity[1] = ""
        await app.check_usb()
        assert player.playing and player.current.id=="cloud" and not player._queued
        player.mpv.command.assert_awaited_with(["playlist-clear"])
        await app.state.close()
    asyncio.run(run())
