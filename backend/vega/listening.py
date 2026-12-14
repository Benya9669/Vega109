"""Local alarm and opt-in listening time accounting."""
from __future__ import annotations

import re
import time
from datetime import datetime

from .model import Track


def alarm_time(value: str) -> str:
    if not isinstance(value, str) or (value and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)):
        raise ValueError("Введите время от 00:00 до 23:59")
    return value


def claim_alarm(settings: dict, now: datetime) -> bool:
    today = now.date().isoformat()
    if settings.get("alarm") != now.strftime("%H:%M") or settings.get("alarm_day") == today:
        return False
    settings["alarm_day"] = today
    return True


class Listening:
    def __init__(self):
        self.track: Track | None = None
        self.last = self.position = self.heard = 0.0
        self.sent = False

    def observe(self, track: Track | None, playing: bool, position: float,
                duration: float, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.track is not track:
            self.track, self.sent, self.heard = track, False, 0.0
            self.last = 0.0
        elapsed, delta = now - self.last, position - self.position
        self.last, self.position = now if playing else 0.0, position
        if (self.sent or not playing or not track or track.source != "nextcloud"
                or duration < 30 or not 0 < elapsed < 3 or not 0 < delta <= 2.5):
            return False
        # mpv reports at a slower cadence than the arbitration loop.
        self.heard += min(delta, elapsed + 0.35)
        if self.heard >= min(240, duration / 2):
            self.sent = True
            return True
        return False
