from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("vega")

_SENSITIVE_QUERY = re.compile(
    r"([?&](?:apiKey|apikey|p|password|key|token|salt)=)[^&\s\"']+", re.IGNORECASE
)


def redact(text: Any) -> str:
    """Strip credentials that might have leaked into an exception or a URL."""
    value = str(text)
    value = _SENSITIVE_QUERY.sub(r"\1***", value)
    return value


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg:
            record.msg = redact(record.msg)
        if record.args:
            try:
                record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
            except TypeError:
                record.args = ()
        return True


def now() -> float:
    return time.time()


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def atomic_write(path: Path, data: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)


def deep_merge(defaults: dict, stored: dict) -> dict:
    result = copy.deepcopy(defaults)
    for key, value in stored.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


DEFAULT_STATE: dict[str, Any] = {
    "version": 1,
    "created_at": "",
    "auth": {
        "password_hash": "",
        "salt": "",
        "sessions": {},
    },
    "settings": {
        "webdav": {},
        "nextcloud": {
            "url": "",
            "api_key": "",
            "username": "",
        },
        "smb": {
            "url": "",
            "username": "",
            "password": "",
            "domain": "",
        },
        "replaygain": "off",
        "auto_resume_nextcloud": True,
        "source_mode": "auto",
        "volume": 40,
        "ynison": False,
        "max_volume": 100,
        "controller": {"scope": "off", "digest": ""},
        "index_hours": 0,
        "stations": [],
        "alarm": "",
        "alarm_day": "",
        "scrobble": False,
        "hifi": {},
        "dac_profiles": {},
        "dac_profiles_b": {},
        "source_levels": {},
        "bt_recovery": False,
        "bt_startup": "",
        "muted": False,
        "bt_name": "VEGA-109 BT",
        "bt_auto_connect": True,
        "dac_format": "auto",
        "dac_rate": 0,
        "equalizer_gains": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    },
    "output": {
        "mode": "auto",
        "preferred_uid": None,
        "last_uid": None,
        "last_node_name": None,
    },
    "player": {
        "index": 0,
        "position": 0.0,
        "repeat": "off",
        "shuffle": False,
        "revision": 0,
        "was_playing": False,
    },
    "bluetooth": {
        "trusted": [],
    },
    "interruption": None,
    "secret": "",
}


class StateStore:
    def __init__(self, state_dir: str | os.PathLike):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        self.state_path = self.dir / "state.json"
        self.queue_path = self.dir / "queue.json"
        self.state: dict[str, Any] = {}
        self.queue: list[dict] = []
        self._save_task: asyncio.Task | None = None
        self._queue_task: asyncio.Task | None = None
        self._dirty = False
        self._queue_dirty = False
        self._closed = False

    def load(self) -> None:
        stored: dict[str, Any] = {}
        if self.state_path.exists():
            try:
                stored = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log.error("Cannot read state: %s", redact(exc))
                backup = self.state_path.with_suffix(f".broken-{int(time.time())}.json")
                try:
                    os.replace(self.state_path, backup)
                except OSError:
                    pass
        self.state = deep_merge(DEFAULT_STATE, stored if isinstance(stored, dict) else {})
        positions = self.player.get("podcast_positions", {})
        self.player["podcast_positions"] = {
            k: v for k, v in (list(positions.items())[-500:] if isinstance(positions, dict) else [])
            if len(k) == 32 and type(v) in (float, int) and 0 < v <= 7*86400
        }
        if not self.state.get("created_at"):
            self.state["created_at"] = iso_now()
        if not self.state.get("secret"):
            self.state["secret"] = new_secret()
        if not isinstance(self.state["auth"].get("sessions"), dict):
            self.state["auth"]["sessions"] = {}
        if self.state["settings"].get("replaygain") not in ("off", "track", "album"):
            self.state["settings"]["replaygain"] = "off"
        if self.state["settings"].get("source_mode") not in ("auto", "nextcloud", "bluetooth"):
            self.state["settings"]["source_mode"] = "auto"
        if self.state["settings"].get("dac_format") not in (
            "auto", "S16_LE", "S24_3LE", "S24_LE", "S32_LE", "F32_LE"
        ):
            self.state["settings"]["dac_format"] = "auto"
        try:
            rate = int(self.state["settings"].get("dac_rate", 0) or 0)
        except (TypeError, ValueError):
            rate = 0
        if rate not in (0, 44100, 48000, 88200, 96000, 176400, 192000):
            rate = 0
        self.state["settings"]["dac_rate"] = rate
        equalizer = self.state["settings"].get("equalizer_gains")
        if not isinstance(equalizer, list) or len(equalizer) != 8:
            self.state["settings"]["equalizer_gains"] = [0.0] * 8
        else:
            cleaned = []
            for value in equalizer:
                try:
                    cleaned.append(max(-12.0, min(12.0, float(value))))
                except (TypeError, ValueError):
                    cleaned.append(0.0)
            self.state["settings"]["equalizer_gains"] = cleaned
        if self.state["output"].get("mode") not in ("auto", "pinned"):
            self.state["output"]["mode"] = "auto"
        try:
            volume = int(self.state["settings"].get("volume", 40))
        except (TypeError, ValueError):
            volume = 40
        settings = self.state["settings"]
        hours = settings.get("index_hours")
        if type(hours) is not int or hours not in (0, 1, 6, 12, 24):
            settings["index_hours"] = 0
        controller = settings.get("controller")
        if (not isinstance(controller, dict) or controller.get("scope") not in ("read", "control")
                or not isinstance(controller.get("digest"), str)
                or not re.fullmatch("[a-f0-9]{64}", controller["digest"])):
            settings["controller"] = {"scope": "off", "digest": ""}
        limit = self.state["settings"].get("max_volume")
        if type(limit) is not int or not 1 <= limit <= 100:
            limit = 100
        from .hifi import options, source_levels
        for key in ("dac_profiles", "dac_profiles_b"):
            if not isinstance(settings.get(key), dict):
                log.warning("Invalid profile collection %s", key)
                settings[key] = {}
        try:
            options(settings.get("hifi"))
        except (ValueError, OverflowError):
            log.warning("Invalid Hi-Fi settings, keeping master muted")
            settings["hifi"] = {}
            settings["muted"] = True
        try:
            settings["source_levels"] = source_levels(settings.get("source_levels", {}))
        except ValueError:
            log.warning("Invalid input levels, keeping master muted")
            settings["source_levels"] = source_levels({})
            settings["muted"] = True
        self.state["settings"]["max_volume"] = limit
        self.state["settings"]["volume"] = max(0, min(limit, volume))
        self.state["settings"]["muted"] = bool(self.state["settings"].get("muted"))

        if self.queue_path.exists():
            try:
                payload = json.loads(self.queue_path.read_text(encoding="utf-8"))
                queue = payload.get("queue", []) if isinstance(payload, dict) else payload
                if isinstance(queue, list):
                    self.queue = [q for q in queue if isinstance(q, dict)]
            except (OSError, ValueError) as exc:
                log.error("Cannot read queue: %s", redact(exc))
                self.queue = []

    @property
    def auth(self) -> dict:
        return self.state["auth"]

    @property
    def settings(self) -> dict:
        return self.state["settings"]

    @property
    def output(self) -> dict:
        return self.state["output"]

    @property
    def player(self) -> dict:
        return self.state["player"]

    @property
    def secret(self) -> str:
        return self.state["secret"]

    def touch(self) -> None:
        self._dirty = True
        self._schedule()

    def touch_queue(self) -> None:
        self._queue_dirty = True
        self._schedule()

    def _schedule(self) -> None:
        if self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._save_task is None or self._save_task.done():
            self._save_task = loop.create_task(self._delayed_save())

    async def _delayed_save(self) -> None:
        try:
            await asyncio.sleep(0.35)
        except asyncio.CancelledError:
            return
        await self.flush()

    @property
    def unsaved(self) -> bool:
        return self._dirty or self._queue_dirty

    async def flush(self) -> None:
        if self._dirty:
            self._dirty = False
            try:
                atomic_write(
                    self.state_path,
                    json.dumps(self.state, ensure_ascii=False, separators=(",", ":")),
                )
            except OSError as exc:
                self._dirty = True
                log.error("Cannot save state: %s", redact(exc))
        if self._queue_dirty:
            self._queue_dirty = False
            try:
                atomic_write(
                    self.queue_path,
                    json.dumps(
                        {"queue": self.queue},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
            except OSError as exc:
                self._queue_dirty = True
                log.error("Cannot save queue: %s", redact(exc))

    async def close(self) -> None:
        self._closed = True
        if self._save_task and not self._save_task.done():
            self._save_task.cancel()
            try:
                await self._save_task
            except (asyncio.CancelledError, Exception):
                pass
        await self.flush()

    def session_token_hash(self, token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()
