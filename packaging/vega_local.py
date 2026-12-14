"""Controller transport shared by optional devices. Loopback only, no redirects."""
import json
import os
import re
from pathlib import Path
from http.client import HTTPConnection, HTTPException


class Rejected(OSError):
    """Controller online, but it cannot execute this command."""


class Controller:
    def __init__(self, port: int):
        token = os.environ.get("VEGA_CONTROLLER", "")
        if not token and os.environ.get("CREDENTIALS_DIRECTORY"):
            token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "controller").read_text("ascii").strip()
        if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token) or not 1 <= port <= 65535:
            raise ValueError("Проверьте VEGA_CONTROLLER и порт")
        self.port = port
        self.headers = {"Authorization": "Bearer " + token, "X-Vega-Request": "1",
                        "Content-Type": "application/json"}

    def _read(self, action=None, art: str = "") -> bytes:
        path = "/api/controller"
        if art:
            if not re.fullmatch("[a-f0-9]{64}", art):
                raise ValueError("Неверная версия обложки")
            path += "?art=" + art
        limit = 4 * 1024**2 if art else 65536
        conn = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            body = json.dumps(action).encode() if action else None
            conn.request("POST" if body else "GET", path, body=body, headers=self.headers)
            with conn.getresponse() as response:
                if action and response.status in (400, 409):
                    raise Rejected(f"HTTP {response.status}")
                if response.status != 200:
                    raise OSError(f"Vega HTTP {response.status}")
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise ValueError("Ответ слишком большой")
                return data
        except HTTPException as exc:
            raise OSError("Ошибка протокола Vega") from exc
        finally:
            conn.close()

    def cover(self, key: str) -> bytes:
        if not key:
            raise ValueError("Нет обложки")
        return self._read(art=key)

    def state(self, action: dict | None = None) -> dict:
        try:
            data = json.loads(self._read(action))
        except Rejected as exc:
            # E.g. missing receiver component. Do not power-cycle the current input.
            import logging
            logging.warning("Команда отклонена (%s)", exc)
            data = json.loads(self._read())
        if (not isinstance(data, dict) or type(data.get("volume")) is not int
                or any(type(data.get(k)) is not bool for k in ("playing", "muted", "output"))):
            raise ValueError("Нет состояния Vega")
        return data
