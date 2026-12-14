"""SMB protocol helpers shared by the Vega app and the root mount helper.

Kept stdlib-only so `vega.smb_mount` can run without the web dependencies.
"""
from __future__ import annotations

import re

SMB_VERSIONS = ("3.1.1", "3.0", "2.1", "2.0", "1.0")

_ALIASES = {
    "3.11": "3.1.1",
    "3.0.2": "3.0",
    "3.02": "3.0",
    "3": "3.0",
    "2": "2.1",
    "1": "1.0",
    "auto": "",
    "": "",
}

_RETRY_ERRORS = {22, 95, 2, 5, 32, 71}
_ERROR_RE = re.compile(r"mount error\((\d+)\)")


def normalize_version(value: str) -> str:
    """Return one of SMB_VERSIONS or "" for automatic negotiation."""
    text = (value or "").strip()
    if text in SMB_VERSIONS:
        return text
    return _ALIASES.get(text, "")


def mount_attempts(version: str = "") -> list[dict]:
    """Ordered mount attempts.

    `compat` includes the historical options (iocharset, noperm, noserverino);
    without it Vega retries with a minimal option set, because an unavailable
    UTF-8 NLS module or a picky server turns those into EINVAL.
    """
    selected = normalize_version(version)
    if selected:
        return [
            {"version": selected, "compat": True},
            {"version": selected, "compat": False},
        ]
    return [
        {"version": "", "compat": True},
        {"version": "", "compat": False},
        {"version": "3.0", "compat": False},
        {"version": "2.1", "compat": False},
        {"version": "2.0", "compat": False},
        {"version": "1.0", "compat": False},
    ]


def build_mount_options(
    attempt: dict,
    uid: int,
    gid: int,
    credentials: str | None,
) -> list[str]:
    options = [
        "ro",
        "soft",
        f"uid={uid}",
        f"gid={gid}",
        "file_mode=0640",
        "dir_mode=0750",
    ]
    if attempt.get("compat"):
        options.extend(["noserverino", "noperm", "iocharset=utf8"])
    if attempt.get("version"):
        options.append(f"vers={attempt['version']}")
    options.append(f"credentials={credentials}" if credentials else "guest")
    return options


def parse_mount_error(stderr: str) -> int | None:
    match = _ERROR_RE.search(stderr or "")
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def should_retry(stderr: str) -> bool:
    """Retry only when the failure can be caused by the dialect/options.

    Authentication (13), DNS (6), refused/unreachable (111/112/113/115) and
    timeouts (110) stop the ladder immediately.
    """
    code = parse_mount_error(stderr)
    return code in _RETRY_ERRORS


def error_hint(stderr: str, version: str = "") -> str:
    code = parse_mount_error(stderr)
    if code == 22:
        if normalize_version(version):
            return " Попробуйте другую версию SMB или «Авто»."
        return (
            " Код 22: не удалось согласовать диалект SMB — проверьте, разрешён ли "
            "SMB1/SMB2 на NAS, или выберите версию вручную."
        )
    if code == 13:
        return " Проверьте имя пользователя, пароль и домен SMB."
    if code in (6, 113):
        return " Сервер SMB не найден по имени — попробуйте IP-адрес."
    if code in (111, 112, 115):
        return " SMB-сервер недоступен — проверьте сеть и адрес."
    return ""
