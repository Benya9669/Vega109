#!/usr/bin/env python3
"""Root-side SMB mount helper for Vega.

This is intentionally a tiny stdlib-only program.  It is started by systemd
when /var/lib/vega/smb_mount.json changes and mounts the requested share with
kernel CIFS.  The unprivileged Vega process never gets mount privileges.
"""
from __future__ import annotations

import json
import os
import pwd
import re
import subprocess
import sys
import time
from pathlib import Path

from vega.smb_proto import (
    build_mount_options,
    error_hint,
    mount_attempts,
    normalize_version,
    should_retry,
)

CONFIG = Path(os.environ.get("VEGA_STATE_DIR", "/var/lib/vega")) / "smb_mount.json"
STATUS = Path(os.environ.get("VEGA_SMB_STATUS", "/run/vega-smb/status.json"))
MOUNT = Path(os.environ.get("VEGA_SMB_MOUNT", "/mnt/vega-smb"))
HOST_RE = re.compile(r"^[A-Za-z0-9._: -]+$")
MOUNT_TIMEOUT = 15


def write_status(
    state: str,
    mounted: bool = False,
    error: str = "",
    version: str = "",
    attempt: int = 0,
) -> None:
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "state": state,
        "mounted": mounted,
        "error": error[-800:],
        "version": normalize_version(version),
        "attempt": attempt,
        "at": int(time.time()),
        "mountpoint": str(MOUNT),
    }
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, STATUS)


def unmount() -> None:
    if not MOUNT.is_mount():
        return
    for _ in range(3):
        result = subprocess.run(
            ["umount", str(MOUNT)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
        )
        if result.returncode == 0:
            return
        time.sleep(0.5)
    subprocess.run(
        ["umount", "-l", str(MOUNT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
    )


def read_config() -> dict:
    try:
        payload = json.loads(CONFIG.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def main() -> int:
    config = read_config()
    if not config.get("enabled"):
        unmount()
        write_status("disabled")
        return 0

    server = str(config.get("server") or "").strip()
    share = str(config.get("share") or "").strip().strip("/")
    if not server or not share or not HOST_RE.match(server) or "/" in share:
        write_status("error", False, "Некорректная SMB-ссылка")
        return 1

    try:
        vega = pwd.getpwnam("vega")
        uid, gid = vega.pw_uid, vega.pw_gid
    except KeyError:
        uid = gid = 1000

    MOUNT.mkdir(parents=True, exist_ok=True)
    credentials = None
    try:
        unmount()
        run_dir = STATUS.parent
        run_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(run_dir, 0o755)
        except OSError:
            pass
        username = str(config.get("username") or "")
        password = str(config.get("password") or "")
        domain = str(config.get("domain") or "")
        if username:
            if "\n" in username or "\n" in password or "\n" in domain:
                write_status("error", False, "Недопустимые символы в учётных данных SMB")
                return 1
            credentials = run_dir / "credentials"
            credentials.write_text(
                f"username={username}\npassword={password}\ndomain={domain}\n",
                encoding="utf-8",
            )
            os.chmod(credentials, 0o600)

        source = f"//{server}/{share}"
        version = config.get("version", "")
        last_error = ""
        used_version = ""
        attempt_no = 0
        for index, attempt in enumerate(mount_attempts(version), 1):
            attempt_no = index
            used_version = attempt["version"]
            write_status("mounting", False, "", used_version, index)
            options = build_mount_options(
                attempt, uid, gid, str(credentials) if credentials else None
            )
            try:
                result = subprocess.run(
                    ["mount", "-t", "cifs", source, str(MOUNT), "-o", ",".join(options)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=MOUNT_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                last_error = "SMB-сервер не ответил"
                unmount()
                break
            if result.returncode == 0:
                write_status("online", True, "", used_version, index)
                return 0
            last_error = (
                result.stderr.decode("utf-8", "replace").strip()
                or "mount.cifs завершился с ошибкой"
            )
            if not should_retry(last_error):
                break

        if not last_error:
            last_error = "mount.cifs завершился с ошибкой"
        write_status(
            "error",
            False,
            last_error + error_hint(last_error, version),
            used_version,
            attempt_no,
        )
        return 1
    except Exception as exc:
        write_status("error", False, str(exc))
        return 1
    finally:
        if credentials is not None:
            try:
                credentials.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
