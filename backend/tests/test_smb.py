from __future__ import annotations

import asyncio
import json
import wave
from pathlib import Path

import pytest

from vega.model import Track
from vega.smb import SmbError, SmbLibrary, normalize_smb_url
from vega.smb_proto import (
    build_mount_options,
    error_hint,
    mount_attempts,
    normalize_version,
    parse_mount_error,
    should_retry,
)
from vega.state import StateStore


def test_smb_url_normalization():
    assert normalize_smb_url("smb://nas/music/Albums")["subpath"] == "Albums"
    assert normalize_smb_url("\\\\nas\\music\\Albums")["url"] == "smb://nas/music/Albums"
    assert normalize_smb_url("nas/music")["share"] == "music"
    with pytest.raises(SmbError):
        normalize_smb_url("smb://nas")
    with pytest.raises(SmbError):
        normalize_smb_url("https://nas/music")


def test_smb_browse_metadata_and_all_tracks(tmp_path, monkeypatch):
    mount = tmp_path / "mount"
    album = mount / "Music" / "Album"
    album.mkdir(parents=True)
    track = album / "01 Test Track.flac"
    track.write_bytes(b"not-a-real-flac")

    state = StateStore(tmp_path / "state")
    state.load()
    state.settings["smb"]["url"] = "smb://nas/music"
    lib = SmbLibrary(
        state,
        mount_path=str(mount),
        status_path=str(tmp_path / "status.json"),
        cache_dir=str(tmp_path / "cache"),
    )
    # Path.is_mount is a syscall; pretend the test directory is a CIFS mount.
    monkeypatch.setattr(Path, "is_mount", lambda self: True)

    data = asyncio.run(lib.browse(""))
    assert data["dirs"][0]["name"] == "Music"
    data = asyncio.run(lib.browse("Music/Album"))
    assert data["tracks"][0]["title"] == "01 Test Track"
    assert data["tracks"][0]["album"] == "Album"
    assert data["tracks"][0]["source"] == "smb"

    from PIL import Image
    import io
    assert data["tracks"][0]["cover_art"] is None
    cover = album / "Folder.JPG"
    Image.new("RGB",(250,250)).save(cover)
    folder = asyncio.run(lib.browse("Music/Album"))
    key = folder["tracks"][0]["cover_art"]
    assert key.startswith("smb-art-") and "Album" not in key
    assert Image.open(io.BytesIO(asyncio.run(lib.cover(key,96)))).size==(96,96)
    with pytest.raises(SmbError):
        asyncio.run(lib.cover("smb-art-../image",96))
    cover.write_bytes(b"bad")
    with pytest.raises(SmbError):
        asyncio.run(lib.cover(key,96))
    tracks = asyncio.run(lib.all_tracks(0, 10))
    assert len(tracks) == 1
    uri = asyncio.run(lib.file_uri(tracks[0].id))
    assert uri.startswith("file:")

    with pytest.raises(SmbError):
        asyncio.run(lib.browse("../../etc"))


def test_smb_playback_refreshes_audio_info_from_file_for_old_queue(tmp_path, monkeypatch):
    pytest.importorskip("mutagen")
    mount = tmp_path / "mount"
    mount.mkdir()
    path = mount / "sample.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(3)
        audio.setframerate(96000)
        audio.writeframes(b"\0" * 576)

    state = StateStore(tmp_path / "state")
    state.load()
    state.settings["smb"]["url"] = "smb://nas/music"
    library = SmbLibrary(state, mount_path=str(mount))
    monkeypatch.setattr(Path, "is_mount", lambda self: True)
    restored = Track.from_json({"id": "smb:sample.wav", "title": "Sample", "source": "smb"})
    assert restored.bit_depth is None

    assert asyncio.run(library.file_uri(restored.id, track=restored)) == path.as_uri()
    assert (restored.bit_depth, restored.bitrate, restored.sample_rate) == (24, 4608, 96000)


def test_smb_version_normalization_and_attempts():
    assert normalize_version("") == ""
    assert normalize_version("auto") == ""
    assert normalize_version("3.11") == "3.1.1"
    assert normalize_version("3.02") == "3.0"
    assert normalize_version("1") == "1.0"
    assert normalize_version("bogus") == ""

    auto = mount_attempts("")
    assert auto[0] == {"version": "", "compat": True}
    assert auto[1] == {"version": "", "compat": False}
    assert [item["version"] for item in auto[-4:]] == ["3.0", "2.1", "2.0", "1.0"]
    assert all(item["compat"] is False for item in auto[-4:])

    chosen = mount_attempts("2.1")
    assert chosen == [
        {"version": "2.1", "compat": True},
        {"version": "2.1", "compat": False},
    ]


def test_smb_mount_error_classification():
    assert parse_mount_error("mount error(22): Invalid argument") == 22
    assert parse_mount_error("mount: wrong fs type") is None
    assert should_retry("mount error(22): Invalid argument") is True
    assert should_retry("mount error(13): Permission denied") is False
    assert should_retry("mount error(111): Connection refused") is False
    assert "диалект" in error_hint("mount error(22): Invalid argument")
    assert error_hint("mount error(13): Permission denied").startswith(" Проверьте")

    full = build_mount_options({"version": "1.0", "compat": True}, 1000, 1000, "/run/vega-smb/credentials")
    assert "vers=1.0" in full
    assert "iocharset=utf8" in full
    assert "credentials=/run/vega-smb/credentials" in full
    # Modern CIFS rejects timeo/retrans with "Unknown parameter".
    assert not any(option.startswith(("timeo=", "retrans=")) for option in full)
    minimal = build_mount_options({"version": "2.1", "compat": False}, 1000, 1000, None)
    assert "vers=2.1" in minimal
    assert "iocharset=utf8" not in minimal
    assert "guest" in minimal


def test_smb_version_saved_in_request(tmp_path, monkeypatch):
    state = StateStore(tmp_path / "state")
    state.load()
    lib = SmbLibrary(
        state,
        mount_path=str(tmp_path / "mount"),
        status_path=str(tmp_path / "status.json"),
        cache_dir=str(tmp_path / "cache"),
    )

    async def fake_wait(timeout: float = 110.0, after_ns: int = 0) -> dict:
        return {"state": "online", "mounted": True, "error": "", "version": "1.0"}

    monkeypatch.setattr(lib, "_wait_status", fake_wait)
    asyncio.run(lib.configure("smb://nas/music", "user", "pass", "", "1.0"))

    request = json.loads((tmp_path / "state" / "smb_mount.json").read_text(encoding="utf-8"))
    assert request["version"] == "1.0"
    assert lib.public_settings()["version"] == "1.0"
