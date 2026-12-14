"""Read bounded CUE/LRC sidecars from an already validated music directory."""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 256 * 1024


def read_text(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Not a regular sidecar")
    def local_file(name: str, flags: int) -> int:
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=local_file) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("Invalid sidecar")
        raw = stream.read(MAX_BYTES + 1)
    return decode_text(raw)


def decode_text(raw: bytes) -> str:
    if len(raw) > MAX_BYTES:
        raise ValueError("Oversized sidecar")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1251")
    if "\0" in text or any(len(line) > 4096 for line in text.splitlines()):
        raise ValueError("Invalid sidecar text")
    return text


@dataclass
class CueTrack:
    number: int
    file: str
    album: str
    artist: str
    title: str = ""
    start: float = -1
    end: float = 0

    def uri(self, path: Path) -> str:
        # Only the server-resolved local URI goes into the EDL. mpv counts bytes.
        uri = path.as_uri()
        length = f",{self.end - self.start:.9f}" if self.end else ""
        return f"edl://%{len(uri.encode())}%{uri},{self.start:.9f}{length}"


def parse_cue(text: str) -> list[CueTrack]:
    tracks: list[CueTrack] = []
    filename = artist = album = ""
    files = set()
    for line in text.splitlines():
        fields = line.strip().split(None, 1)
        if not fields:
            continue
        key = fields[0].upper()
        value = fields[1] if len(fields) == 2 else ""
        if key == "FILE":
            match = re.fullmatch(r'(?:"([^"]+)"|([^\s"]+))\s+[\w]+', value)
            if not match or (filename and (not tracks or tracks[-1].file != filename)):
                raise ValueError("Invalid FILE")
            filename = match[1] or match[2]
            if (filename.startswith(".") or any(c in filename for c in "/\\:")
                    or not filename.isprintable() or filename.casefold() in files):
                raise ValueError("Invalid local filename")
            files.add(filename.casefold())
        elif key == "TRACK":
            match = re.fullmatch(r"([0-9]{1,2})\s+AUDIO", value, re.I)
            if not filename or not match or int(match[1]) <= (tracks[-1].number if tracks else 0):
                raise ValueError("Invalid TRACK")
            tracks.append(CueTrack(int(match[1]), filename, album, artist))
        elif key in ("TITLE", "PERFORMER"):
            value = value.strip('"')[:256]
            if tracks:
                if key == "TITLE":
                    tracks[-1].title = value
                else:
                    tracks[-1].artist = value
            elif key == "TITLE":
                album = value
            else:
                artist = value
        elif key == "INDEX":
            match = re.fullmatch(r"([0-9]{1,2})\s+([0-9]{1,4}):([0-5][0-9]):([0-9]{2})", value)
            if not tracks or not match or int(match[4]) >= 75 or tracks[-1].file != filename:
                raise ValueError("Invalid INDEX")
            if int(match[1]) != 1:
                continue
            if tracks[-1].start >= 0:
                raise ValueError("Duplicate INDEX 01")
            start = int(match[2]) * 60 + int(match[3]) + int(match[4]) / 75
            tracks[-1].start = start
            if len(tracks) > 1 and tracks[-2].file == filename:
                if tracks[-2].start >= start:
                    raise ValueError("Unordered INDEX")
                tracks[-2].end = start
    if not tracks or tracks[-1].file != filename or any(t.start < 0 for t in tracks):
        raise ValueError("Incomplete CUE")
    return tracks


_TAG = re.compile(r"\[([0-9]{1,4}):([0-5][0-9])(?:[.:]([0-9]{1,3}))?\]")


def lyrics(text: str, cue: CueTrack | None = None) -> list[dict]:
    offset = re.search(r"\[offset:\s*([+-]?[0-9]{1,7})\]", text, re.I)
    # Positive LRC offset makes the line appear earlier.
    shift = int(offset[1]) if offset else 0
    start = round(cue.start * 1000) if cue else 0
    end = round(cue.end * 1000) if cue and cue.end else None
    rows = []
    for line in text.splitlines():
        line = line.strip()
        pos = 0
        stamps = []
        while match := _TAG.match(line, pos):
            pos = match.end()
            stamp = (int(match[1]) * 60 + int(match[2])) * 1000
            stamps.append(max(0, stamp + int((match[3] or "").ljust(3, "0")) - shift))
        for stamp in stamps:
            if stamp >= start and (end is None or stamp < end):
                rows.append({"ms": stamp - start, "text": line[pos:].strip()[:320]})
                if len(rows) > 1500:
                    raise ValueError("Too many lyric lines")
    return sorted(rows, key=lambda row: row["ms"]) if any(row["text"] for row in rows) else []
