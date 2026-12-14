import asyncio
from pathlib import Path

import pytest

from vega import sidecar, usb
from vega.model import Track
from vega.smb import SmbError, SmbLibrary
from vega.state import StateStore


CUE = '''PERFORMER "Группа"
TITLE "Ветер"
FILE "Диск, 100%;.flac" WAVE
  TRACK 01 AUDIO
    TITLE "Январь"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    PERFORMER "Дуэт"
    TITLE "Апрель"
    INDEX 00 01:59:55
    INDEX 01 02:00:15
'''


@pytest.mark.parametrize("source", ["smb", "usb"])
def test_cue_browse_queue_restore_and_lrc(tmp_path, monkeypatch, source):
    folder = tmp_path / "mount" / "Музыка"
    folder.mkdir(parents=True)
    file = folder / "Диск, 100%;.flac"
    file.write_bytes(b"fixture")
    sheet = folder / "Album.Cue"
    sheet.write_text(CUE, encoding="cp1251")
    file.with_suffix(".LRC").write_text(
        "[offset:+100]\n[00:00.30][02:00.300]Раз\n[02:03.5]Два", encoding="utf-16")
    if source == "usb":
        monkeypatch.setattr(usb, "MOUNT", folder.parent)
        monkeypatch.setattr(usb, "detect", lambda: ("test", "1"))
        library = usb.UsbLibrary()
        asyncio.run(library.refresh())
    else:
        state = StateStore(tmp_path / "state")
        state.load()
        state.settings["smb"]["url"] = "smb://nas/share"
        monkeypatch.setattr(Path, "is_mount", lambda p: True)
        library = SmbLibrary(state, mount_path=str(folder.parent))

    async def verify():
        rows = (await library.browse(folder.name))["tracks"]
        assert [row["title"] for row in rows] == ["Январь", "Апрель"]
        assert [row["artist"] for row in rows] == ["Группа", "Дуэт"]
        assert [row["track"] for row in rows] == [1, 2]
        assert rows[0]["duration"] == 120.2
        for i, row in enumerate(rows):
            assert row["source"] == source and row["album"] == "Ветер"
            assert (await library.all_tracks(i, 1))[0].id == row["id"]
        assert await library.all_tracks(2, 1) == []
        restored = Track.from_json(rows[1])
        uri = file.as_uri()
        assert await library.file_uri(restored.id, track=restored) == f"edl://%{len(uri)}%{uri},120.200000000"
        assert (await library.file_uri(rows[0]["id"])).endswith(",0.000000000,120.200000000")
        assert await library.lyrics(rows[0]["id"]) == [{"ms": 200, "text": "Раз"}]
        assert await library.lyrics(restored.id) == [{"ms": 0, "text": "Раз"}, {"ms": 3200, "text": "Два"}]
        with pytest.raises(SmbError):
            await library.file_uri(restored.id.replace(":02:", ":99:"))
        sheet.write_text(CUE.replace("02:00:15", "02:00:16"), encoding="utf-8-sig")
        with pytest.raises(SmbError):
            await library.file_uri(restored.id)
        sheet.write_text(CUE + 'FILE "absent.wav" WAVE\nTRACK 03 AUDIO\nINDEX 01 00:00:00', encoding="utf8")
        raw = (await library.browse(folder.name))["tracks"]
        assert len(raw) == 1 and await library.file_uri(raw[0]["id"]) == uri

    asyncio.run(verify())


@pytest.mark.parametrize("bad", ["../test.flac", "/test.flac", ".private.flac", r"C:\test.flac",
                                  "https://server/test.wav", r"..\test.wav"])
def test_cue_never_accepts_paths(bad):
    with pytest.raises(ValueError):
        sidecar.parse_cue(CUE.replace("Диск, 100%;.flac", bad))


@pytest.mark.parametrize("bad", ["00:00:00", "01:60:00", "02:02:75", "00:-1:10", "0"])
def test_bad_index(bad):
    with pytest.raises(ValueError):
        sidecar.parse_cue(CUE.replace("02:00:15", bad))


def test_sidecar_limits_and_lrc(tmp_path):
    path = tmp_path / "audio.lrc"
    path.write_bytes(b"x" * (sidecar.MAX_BYTES + 1))
    with pytest.raises(ValueError):
        sidecar.read_text(path)
    with pytest.raises(ValueError):
        sidecar.lyrics("[00:01]a\n" * 1501)
    assert sidecar.lyrics("[ar:Artist]\n[00:62]bad") == []
    assert sidecar.lyrics("[00:03.99]Б\n[00:01]А\n[offset:-20]") == [
        {"ms": 1020, "text": "А"}, {"ms": 4010, "text": "Б"}]
    multi = sidecar.parse_cue(CUE + "FILE disc2.wav WAVE\nTRACK 03 AUDIO\nINDEX 01 00:00:00")
    assert multi[1].end == multi[2].start == 0
