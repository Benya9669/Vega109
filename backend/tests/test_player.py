from __future__ import annotations

import asyncio

from vega.model import Track
from vega.mpv import AudioInfo, MpvClient, MpvError
from vega.player import PlaybackEngine
from vega.state import StateStore


class FakeEngine(PlaybackEngine):
    async def _load_current(self, *, autoplay: bool, start=None) -> bool:
        self.loaded = True
        self.playing = autoplay
        self.wanted_playing = autoplay
        self.last_error = None
        return True

    async def _stop_mpv(self) -> None:
        self.loaded = False


class ConnectedMpv(MpvClient):
    def is_alive(self):
        return True

    async def command(self, command, timeout=10.0):
        pass


def make_engine(state, tmp_path):
    async def url(track: Track) -> str:
        return f"http://127.0.0.1/stream/{track.id}"

    return FakeEngine(state, str(tmp_path / "mpv.sock"), url)


def track(i: int) -> Track:
    return Track(id=f"track-{i}", title=f"Track {i}", artist="Artist", duration=120)


def test_queue_order_and_persistence(tmp_path):
    async def run():
        state = StateStore(tmp_path)
        state.load()
        engine = make_engine(state, tmp_path)
        await engine.play_tracks([track(1), track(2), track(3)], 1)
        await engine.add([track(4)])
        await engine.play_next(track(5))
        assert [t.id for t in engine.queue] == [
            "track-1", "track-2", "track-5", "track-3", "track-4"
        ]
        await engine.move(4, 0)
        assert [t.id for t in engine.queue] == [
            "track-4", "track-1", "track-2", "track-5", "track-3"
        ]
        assert engine.current.id == "track-2"
        await engine.seek(37.5)
        await engine.set_repeat("all")
        await engine.set_shuffle(True)
        await state.flush()
        await state.close()

        restored_state = StateStore(tmp_path)
        restored_state.load()
        restored = make_engine(restored_state, tmp_path)
        assert [t.id for t in restored.queue] == [
            "track-4", "track-1", "track-2", "track-5", "track-3"
        ]
        assert restored.current.id == "track-2"
        assert restored.position == 37.5
        assert restored.repeat == "all"
        assert restored.shuffle is True
        await restored_state.close()

    asyncio.run(run())


def test_queue_remove_current_keeps_indices_consistent(tmp_path):
    async def run():
        state = StateStore(tmp_path)
        state.load()
        engine = make_engine(state, tmp_path)
        await engine.play_tracks([track(1), track(2), track(3)], 1)
        await engine.remove(1)
        assert [t.id for t in engine.queue] == ["track-1", "track-3"]
        assert engine.index == 1
        assert engine.playing is False
        await engine.remove(0)
        assert engine.index == 0
        assert engine.current.id == "track-3"
        await state.close()

    asyncio.run(run())


def test_mpv_audio_info_uses_selected_track_and_source_precision(tmp_path):
    class PropertyMpv(MpvClient):
        async def get_property(self, name, timeout=4.0):
            requests.append(name)
            if name not in properties:
                raise MpvError("property unavailable")
            return properties[name]

    requests = []
    properties = {
        "current-tracks/audio": {
            "codec": "flac",
            "demux-samplerate": 96000,
            "demux-bitrate": 2_000_500,
            "format-name": "s32",
        },
    }
    mpv = PropertyMpv(tmp_path / "mpv.sock")
    assert asyncio.run(mpv.get_audio_info()) == AudioInfo("FLAC", None, 2001, 96000)
    assert requests == ["current-tracks/audio","audio-params","audio-out-params"]
    properties["audio-params"] = {"format":"s32", "samplerate":96000, "channel-count":2}
    properties["audio-out-params"] = {"format":"float", "samplerate":48000, "channel-count":2}
    info = asyncio.run(mpv.get_audio_info())
    assert info.decoder == {"format":"s32","rate":96000,"channels":2}
    assert info.output == {"format":"float","rate":48000,"channels":2}
    assert info.bit_depth is None
    properties["audio-params"] = {"format":"unknown", "samplerate":96000}
    properties["audio-out-params"] = "unavailable"

    properties["current-tracks/audio"] = {"codec": "pcm_s24le"}
    properties["audio-params/samplerate"] = 48000
    properties["audio-bitrate"] = 2_304_000
    assert asyncio.run(mpv.get_audio_info()) == AudioInfo("PCM", 24, 2304, 48000)

    properties.clear()
    assert asyncio.run(mpv.get_audio_info()) == AudioInfo()


def test_audio_snapshot_correlates_flac_header_with_active_load(tmp_path):
    async def run():
        state = StateStore(tmp_path)
        state.load()
        tokens = iter(("first-load", "second-load"))

        async def url(track):
            return f"http://127.0.0.1:8080/internal/stream/{next(tokens)}"

        engine = PlaybackEngine(state, str(tmp_path / "mpv.sock"), url)

        class FakeMpv(ConnectedMpv):
            async def load(self, url, start=0.0, pause=False):
                self.token = url.rsplit("/", 1)[-1]
                if self.token == "first-load":
                    # The proxy sees the header before mpv finishes opening the stream.
                    engine.report_stream_audio_info(self.token, 24, 96000)

            async def get_audio_info(self):
                if self.token == "first-load":
                    return AudioInfo("FLAC", None, 1900, 48000)
                return AudioInfo("MP3", None, 192, 44100)

        first = Track(id="first", title="First", suffix="flac", bit_depth=16, sample_rate=44100)
        second = Track(id="second", title="Second", suffix="flac", bit_depth=24, sample_rate=96000)
        engine.mpv = FakeMpv(tmp_path / "mpv.sock")
        assert await engine.play_tracks([first, second])
        exact = {"format": "FLAC", "bit_depth": 24, "bitrate": 1900, "sample_rate": 96000}
        assert engine.snapshot()["audio_info"] == exact
        await engine.pause()
        assert engine.snapshot()["audio_info"] == exact

        assert await engine.next()
        engine.report_stream_audio_info("first-load", 32, 192000)
        transcoded = {"format": "MP3", "bit_depth": None, "bitrate": 192, "sample_rate": 44100}
        assert engine.snapshot()["audio_info"] == transcoded
        await engine.remove(1)
        assert engine.snapshot()["audio_info"]["bit_depth"] == 16
        await state.close()

        restored_state = StateStore(tmp_path)
        restored_state.load()
        restored = PlaybackEngine(restored_state, str(tmp_path / "mpv.sock"), url)
        assert restored.snapshot()["audio_info"] == {
            "format": "FLAC", "bit_depth": 16, "bitrate": None, "sample_rate": 44100,
        }
        await restored_state.close()

    asyncio.run(run())


def test_audio_snapshot_discards_metadata_from_superseded_load(tmp_path):
    async def run():
        state = StateStore(tmp_path)
        state.load()
        tokens = iter(("older", "newer"))
        first_query = asyncio.Event()
        continue_first = asyncio.Event()

        async def url(track):
            return f"http://127.0.0.1:8080/internal/stream/{next(tokens)}"

        engine = PlaybackEngine(state, str(tmp_path / "mpv.sock"), url)

        class FakeMpv(ConnectedMpv):
            async def load(self, url, start=0.0, pause=False):
                self.token = url.rsplit("/", 1)[-1]

            async def get_audio_info(self):
                if self.token == "older":
                    first_query.set()
                    await continue_first.wait()
                    return AudioInfo("FLAC", 24, 1900, 96000)
                return AudioInfo("FLAC", None, None, 44100)

        mpv = FakeMpv(tmp_path / "mpv.sock")
        engine.mpv = mpv
        file = Track(id="same-file", title="Same file", suffix="flac")
        older = asyncio.create_task(engine.play_tracks([file]))
        await asyncio.wait_for(first_query.wait(), timeout=1)
        newer = asyncio.create_task(engine.play_index(0))
        await asyncio.sleep(0)
        assert mpv.token == "older"
        engine.report_stream_audio_info("older", 32, 192000)
        assert engine.snapshot()["audio_info"]["bit_depth"] is None
        continue_first.set()
        assert not await older
        assert await newer
        assert engine.snapshot()["audio_info"] == {
            "format": "FLAC", "bit_depth": None, "bitrate": None, "sample_rate": 44100,
        }
        await state.close()

    asyncio.run(run())


def test_audio_bitrate_is_retried_only_once_per_load(tmp_path):
    async def run():
        state = StateStore(tmp_path)
        state.load()
        requests = []

        async def url(track):
            return f"file:///{track.id}.flac"

        class FakeMpv(ConnectedMpv):
            async def load(self, url, start=0.0, pause=False):
                self.url = url

            async def get_audio_info(self):
                return AudioInfo("FLAC", None, None, 96000)

            async def get_audio_bitrate(self):
                requests.append(self.url)
                return 1200 if self.url.endswith("first.flac") else None

        engine = PlaybackEngine(state, str(tmp_path / "mpv.sock"), url)
        mpv = FakeMpv(tmp_path / "mpv.sock")
        engine.mpv = mpv
        tracks = [Track(id=value, title=value, suffix="flac", source="smb") for value in ("first", "second")]
        assert await engine.play_tracks(tracks)
        first_load = engine._audio_load
        await engine._read_late_bitrate(mpv, first_load)
        await engine._read_late_bitrate(mpv, first_load)
        assert engine.snapshot()["audio_info"]["bitrate"] == 1200
        assert await engine.next()
        assert engine.snapshot()["audio_info"]["bitrate"] is None
        await engine._read_late_bitrate(mpv, first_load)
        await engine._read_late_bitrate(mpv, engine._audio_load)
        await engine._read_late_bitrate(mpv, engine._audio_load)
        assert requests == ["file:///first.flac", "file:///second.flac"]
        await state.close()

    asyncio.run(run())


def test_episode_bookmarks_survive_replacement_restart_and_end(tmp_path):
    async def run():
        state = StateStore(tmp_path)
        state.load()
        engine = make_engine(state, tmp_path)
        a, b = [Track(letter*32, letter, source="podcast", duration=3600) for letter in "ab"]
        await engine.play_tracks([a,b])
        await engine.seek(123.25)
        state.settings["hifi"]["gapless"] = True
        assert engine._candidate() is None
        await engine.next()
        assert engine.current is b and engine.position == 0
        await engine.seek(456)
        await engine.play_tracks([track(1)])
        await engine.play_tracks([a,b])
        assert engine.position == 123.25
        await engine.clear()
        await state.close()
        state = StateStore(tmp_path)
        state.load()
        engine = make_engine(state,tmp_path)
        await engine.add([a,b])
        assert engine.position == 123.25
        await engine.play_index(1)
        assert engine.position == 456
        await engine._handle_end_file({"reason":"eof"})
        await engine.stop()
        assert engine.podcast_position(b.id)==0
        await engine.play_index(0)
        assert engine.position==123.25
        await engine._handle_end_file({"reason":"eof"})
        assert engine.current is b and engine.position==0
        assert not state.player["podcast_positions"]
        await state.close()
    asyncio.run(run())

def test_gapless_wrap_only_for_repeat_all(tmp_path):
    async def run():
        state = StateStore(tmp_path)
        state.load()
        state.settings["hifi"]["gapless"] = True
        state.settings["replaygain"] = "off"
        engine = make_engine(state,tmp_path)
        engine.queue = [track(1),track(2)]
        engine.index, engine.loaded = 1, True
        assert engine._candidate() is None
        state.player["repeat"] = "all"
        assert engine._candidate() is engine.queue[0]
        engine._queued = (engine.queue[0],"http://127.0.0.1/stream/a",11)
        await engine._handle_end_file({"reason":"eof","playlist_entry_id":11})
        assert engine.index == 0 and not engine.snapshot()["prefetched"]
        await state.close()
    asyncio.run(run())
