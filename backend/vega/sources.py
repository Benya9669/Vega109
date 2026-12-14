from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional


@dataclass
class ArbitrationInput:
    mode: str
    dac_present: bool
    bt_connected: bool
    bt_streaming: bool
    nc_playing: bool
    nc_has_queue: bool
    auto_resume: bool
    now: float
    nc_track_id: Optional[str] = None
    nc_position: float = 0.0
    nc_index: int = 0


@dataclass
class Actions:
    active: str = "none"
    pause_nc: bool = False
    resume_nc: bool = False
    mute_bt: bool = True
    create_interruption: bool = False
    clear_interruption: bool = False
    started_bluetooth: bool = False
    stopped_bluetooth: bool = False


class SourceArbiter:
    """Pure source arbitration state machine.

    It decides which source owns the output, when Nextcloud must be paused and
    when continuing is safe.  The caller applies the actions to mpv/PipeWire.
    """

    GRACE_SECONDS = 7.0

    def __init__(self):
        self.mode = "auto"
        self.manual_hold = False
        self.interruption: Optional[dict] = None
        self.bt_was_streaming = False
        self.bt_stop_since: Optional[float] = None
        self.active = "none"
        self.last_resume_attempt = 0.0

    def set_mode(self, mode: str) -> None:
        if mode not in ("auto", "nextcloud", "bluetooth"):
            mode = "auto"
        if mode != self.mode:
            self.mode = mode
            self.manual_hold = False
            self.bt_stop_since = None
            self.last_resume_attempt = 0.0

    def take_control(self) -> None:
        """A user command wins over an automatic source switch."""
        self.interruption = None
        self.bt_stop_since = None
        if self.bt_was_streaming and self.mode == "auto":
            self.manual_hold = True

    def user_play_nextcloud(self) -> None:
        self.interruption = None
        self.last_resume_attempt = 0.0
        if self.mode == "bluetooth":
            self.mode = "nextcloud"
        self.manual_hold = self.mode == "auto"

    def user_pause_nextcloud(self) -> None:
        self.interruption = None
        self.last_resume_attempt = 0.0

    def clear_interruption(self) -> None:
        self.interruption = None

    def create_interruption(self, *, reason: str, track_id: Optional[str], position: float, index: int) -> None:
        if self.interruption and self.interruption.get("reason") == reason:
            return
        self.interruption = {
            "reason": reason,
            "track_id": track_id,
            "position": float(position),
            "index": int(index),
            "at": time.time(),
        }

    def tick(self, data: ArbitrationInput) -> Actions:
        actions = Actions()
        now = data.now

        if data.bt_streaming and not self.bt_was_streaming:
            actions.started_bluetooth = True
            self.bt_stop_since = None
        if not data.bt_streaming and self.bt_was_streaming:
            actions.stopped_bluetooth = True
            self.bt_stop_since = now
        self.bt_was_streaming = data.bt_streaming

        if not data.dac_present:
            if data.nc_playing:
                self.create_interruption(
                    reason="dac",
                    track_id=data.nc_track_id,
                    position=data.nc_position,
                    index=data.nc_index,
                )
                actions.pause_nc = True
            actions.active = "none"
            actions.mute_bt = True
            self.active = "none"
            return actions

        if self.mode == "nextcloud":
            actions.active = "nextcloud"
            actions.mute_bt = True
            if data.bt_streaming:
                self.manual_hold = False
            self.active = "nextcloud"
            return actions

        if self.mode == "bluetooth":
            actions.active = "bluetooth" if data.bt_streaming else "bluetooth"
            actions.mute_bt = False
            if data.nc_playing:
                actions.pause_nc = True
            self.active = actions.active
            return actions

        # Automatic mode.
        if data.bt_streaming:
            if self.manual_hold:
                actions.active = "nextcloud"
                actions.mute_bt = True
                self.active = "nextcloud"
                return actions
            if data.nc_playing:
                self.create_interruption(
                    reason="bluetooth",
                    track_id=data.nc_track_id,
                    position=data.nc_position,
                    index=data.nc_index,
                )
                actions.pause_nc = True
            actions.active = "bluetooth"
            actions.mute_bt = False
            self.active = "bluetooth"
            return actions

        # No active phone stream.  Nextcloud is the output immediately (and
        # the phone source is muted), but resume waits for the grace period so
        # a short silence between two phone tracks does not cause a resume.
        # A manual hold also survives the grace period: a phone that briefly
        # resumes must not steal back a playback the user explicitly started.
        # If playback was requested while BT was already idle, there is no
        # falling edge to start this timer. Don't mute a future session forever.
        if self.manual_hold and self.bt_stop_since is None:
            self.bt_stop_since = now
        if (
            self.manual_hold
            and self.bt_stop_since is not None
            and now - self.bt_stop_since >= self.GRACE_SECONDS
        ):
            self.manual_hold = False
        actions.active = "nextcloud"
        actions.mute_bt = True
        self.active = "nextcloud"

        if (
            self.interruption
            and self.interruption.get("reason") == "bluetooth"
            and data.auto_resume
            and data.nc_has_queue
            and not data.nc_playing
            and now - self.last_resume_attempt > 5.0
            and self.bt_stop_since is not None
            and now - self.bt_stop_since >= self.GRACE_SECONDS
        ):
            actions.resume_nc = True
            self.last_resume_attempt = now
        return actions

    def should_show_continue(self, nc_playing: bool) -> bool:
        return bool(self.interruption and not nc_playing)
