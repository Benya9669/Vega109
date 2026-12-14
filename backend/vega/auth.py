from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Optional

PBKDF2_ROUNDS = 260_000
SESSION_TTL = 30 * 24 * 3600


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def hash_password(password: str, salt: Optional[bytes] = None, rounds: int = PBKDF2_ROUNDS) -> str:
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return f"pbkdf2_sha256${rounds}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, rounds_s, salt_s, digest_s = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        rounds = int(rounds_s)
        salt = _unb64(salt_s)
        expected = _unb64(digest_s)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


class AuthManager:
    def __init__(self, state):
        self.state = state
        self.failures: dict[str, list[float]] = {}

    @property
    def configured(self) -> bool:
        return bool(self.state.auth.get("password_hash"))

    def _clean_sessions(self) -> None:
        sessions = self.state.auth.get("sessions", {})
        now = time.time()
        expired = [token for token, item in sessions.items() if float(item.get("expires", 0)) < now]
        for token in expired:
            sessions.pop(token, None)
        if expired:
            self.state.touch()

    def setup(self, password: str) -> str:
        if self.configured:
            raise ValueError("Пароль уже установлен")
        if len(password or "") < 6:
            raise ValueError("Пароль должен быть не короче 6 символов")
        self.state.auth["password_hash"] = hash_password(password)
        self.state.auth["salt"] = ""
        self.state.auth["sessions"] = {}
        token = self.create_session()
        return token

    def check_password(self, password: str) -> bool:
        if not self.configured:
            return False
        return verify_password(password, str(self.state.auth.get("password_hash", "")))

    def create_session(self) -> str:
        self._clean_sessions()
        token = secrets.token_urlsafe(32)
        token_hash = self.state.session_token_hash(token)
        sessions = self.state.auth.setdefault("sessions", {})
        sessions[token_hash] = {
            "created": int(time.time()),
            "expires": int(time.time() + SESSION_TTL),
        }
        self.state.touch()
        return token

    def validate(self, token: Optional[str]) -> bool:
        if not token:
            return False
        token_hash = self.state.session_token_hash(token)
        sessions = self.state.auth.get("sessions", {})
        item = sessions.get(token_hash)
        if not isinstance(item, dict):
            return False
        if float(item.get("expires", 0)) < time.time():
            sessions.pop(token_hash, None)
            self.state.touch()
            return False
        return True

    def revoke(self, token: Optional[str]) -> None:
        if not token:
            return
        sessions = self.state.auth.get("sessions", {})
        sessions.pop(self.state.session_token_hash(token), None)
        self.state.touch()

    def change_password(self, current: str, new: str) -> None:
        if not self.check_password(current):
            raise ValueError("Текущий пароль неверен")
        if len(new or "") < 6:
            raise ValueError("Новый пароль должен быть не короче 6 символов")
        self.state.auth["password_hash"] = hash_password(new)
        self.state.auth["sessions"] = {}
        self.state.touch()

    def login_allowed(self, ip: str) -> bool:
        now = time.time()
        attempts = [t for t in self.failures.get(ip, []) if now - t < 60]
        self.failures[ip] = attempts
        return len(attempts) < 8

    def note_failure(self, ip: str) -> None:
        self.failures.setdefault(ip, []).append(time.time())

    def note_success(self, ip: str) -> None:
        self.failures.pop(ip, None)
