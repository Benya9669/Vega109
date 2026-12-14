from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


def _opt_int(value: Any) -> Optional[int]:
    try:
        if value is None or value == "":
            return None
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    result = _opt_int(value)
    return result if result is not None and result > 0 else None


def _opt_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def restore_cover_art(track: dict) -> dict:
    """Rebuild the local artwork reference for old queue and history entries."""
    if track.get("source") == "yandex" and not track.get("cover_art"):
        track["cover_art"] = "ym-art-" + str(track["id"])
    return track


@dataclass
class Track:
    id: str
    title: str
    artist: str = ""
    album: str = ""
    album_id: Optional[str] = None
    artist_id: Optional[str] = None
    cover_art: Optional[str] = None
    duration: float = 0.0
    track_number: Optional[int] = None
    disc_number: Optional[int] = None
    year: Optional[int] = None
    suffix: str = ""
    content_type: str = ""
    bitrate: Optional[int] = None
    replay_gain: Optional[dict] = None
    source: str = "nextcloud"
    bit_depth: Optional[int] = None
    sample_rate: Optional[int] = None

    def to_json(self) -> dict:
        data = {
            "id": self.id,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "album_id": self.album_id,
            "artist_id": self.artist_id,
            "cover_art": self.cover_art,
            "duration": self.duration,
            "track": self.track_number,
            "disc": self.disc_number,
            "year": self.year,
            "suffix": self.suffix,
            "content_type": self.content_type,
            "bitrate": self.bitrate,
            "replay_gain": self.replay_gain,
            "source": self.source,
        }
        if self.bit_depth is not None:
            data["bit_depth"] = self.bit_depth
        if self.sample_rate is not None:
            data["sample_rate"] = self.sample_rate
        return restore_cover_art(data)

    @classmethod
    def from_json(cls, data: dict) -> "Track":
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            artist=str(data.get("artist", "") or ""),
            album=str(data.get("album", "") or ""),
            album_id=data.get("album_id"),
            artist_id=data.get("artist_id"),
            cover_art=data.get("cover_art"),
            duration=float(data.get("duration", 0) or 0),
            track_number=_opt_int(data.get("track")),
            disc_number=_opt_int(data.get("disc")),
            year=_opt_int(data.get("year")),
            suffix=str(data.get("suffix", "") or ""),
            content_type=str(data.get("content_type", "") or ""),
            bitrate=_opt_int(data.get("bitrate")),
            replay_gain=data.get("replay_gain") or None,
            source=str(data.get("source") or "nextcloud"),
            bit_depth=positive_int(data.get("bit_depth")),
            sample_rate=positive_int(data.get("sample_rate")),
        )

    @classmethod
    def from_subsonic(cls, data: dict) -> "Track":
        rg = data.get("replayGain")
        if not isinstance(rg, dict):
            rg = None
        elif all(v is None for v in rg.values()):
            rg = None
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title") or data.get("name") or "Без названия"),
            artist=str(data.get("artist") or data.get("displayArtist") or ""),
            album=str(data.get("album") or ""),
            album_id=data.get("albumId"),
            artist_id=data.get("artistId"),
            cover_art=data.get("coverArt"),
            duration=float(data.get("duration") or 0),
            track_number=_opt_int(data.get("track")),
            disc_number=_opt_int(data.get("discNumber")),
            year=_opt_int(data.get("year")),
            suffix=str(data.get("suffix", "") or ""),
            content_type=str(data.get("contentType", "") or ""),
            bitrate=_opt_int(data.get("bitRate")),
            bit_depth=positive_int(data.get("bitDepth")),
            sample_rate=positive_int(data.get("samplingRate")),
            replay_gain={
                "track_gain": _opt_float(rg.get("trackGain")),
                "album_gain": _opt_float(rg.get("albumGain")),
                "track_peak": _opt_float(rg.get("trackPeak")),
                "album_peak": _opt_float(rg.get("albumPeak")),
            }
            if rg
            else None,
            source="nextcloud",
        )


@dataclass
class Album:
    id: str
    name: str
    artist: str = ""
    artist_id: Optional[str] = None
    cover_art: Optional[str] = None
    song_count: int = 0
    duration: float = 0.0
    year: Optional[int] = None
    created: Optional[str] = None

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "artist": self.artist,
            "artist_id": self.artist_id,
            "cover_art": self.cover_art,
            "song_count": self.song_count,
            "duration": self.duration,
            "year": self.year,
            "created": self.created,
        }

    @classmethod
    def from_subsonic(cls, data: dict) -> "Album":
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name") or data.get("title") or data.get("album") or "Без названия"),
            artist=str(data.get("artist") or ""),
            artist_id=data.get("artistId"),
            cover_art=data.get("coverArt"),
            song_count=_opt_int(data.get("songCount")) or 0,
            duration=float(data.get("duration") or 0),
            year=_opt_int(data.get("year")),
            created=data.get("created"),
        )


@dataclass
class Artist:
    id: str
    name: str
    album_count: int = 0
    cover_art: Optional[str] = None

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "album_count": self.album_count,
            "cover_art": self.cover_art,
        }


@dataclass
class Playlist:
    id: str
    name: str
    song_count: int = 0
    duration: float = 0.0
    owner: str = ""
    comment: str = ""
    cover_art: Optional[str] = None

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "song_count": self.song_count,
            "duration": self.duration,
            "owner": self.owner,
            "comment": self.comment,
            "cover_art": self.cover_art,
        }


@dataclass
class UsbDac:
    uid: str
    node_id: int
    node_name: str
    description: str
    device_id: Optional[int] = None
    serial: Optional[str] = None
    vendor_id: Optional[str] = None
    product_id: Optional[str] = None
    usb_path: Optional[str] = None
    interface: Optional[str] = None
    alsa_card: Optional[str] = None
    priority: int = 0
    state: str = ""
    actual_format: str = ""
    actual_rate: int = 0
    # Negotiated stream (format, Hz, source), separate from Device.Props.
    live_mode: tuple[str, int, str] = ("", 0, "")

    def to_json(self) -> dict:
        return {
            "uid": self.uid,
            "node_id": self.node_id,
            "node_name": self.node_name,
            "description": self.description,
            "device_id": self.device_id,
            "serial": self.serial,
            "vendor_id": self.vendor_id,
            "product_id": self.product_id,
            "usb_path": self.usb_path,
            "interface": self.interface,
            "alsa_card": self.alsa_card,
            "priority": self.priority,
            "state": self.state,
            "actual_format": self.live_mode[0],
            "actual_rate": self.live_mode[1],
            "actual_source": self.live_mode[2],
        }


@dataclass
class PlaybackState:
    queue: list[Track] = field(default_factory=list)
    index: int = 0
    position: float = 0.0
    playing: bool = False
    repeat: str = "off"
    shuffle: bool = False
    revision: int = 0
    current_loaded: bool = False

    def current(self) -> Optional[Track]:
        if not self.queue:
            return None
        if 0 <= self.index < len(self.queue):
            return self.queue[self.index]
        return None
