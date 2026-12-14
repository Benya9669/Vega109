"""Opt-in, unprivileged update of frontend and backend only."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import urlopen

from . import __version__
from .state import atomic_write

KEY = Path("/etc/vega-update.pub")
ARCHIVE = Path("/opt/vega/update.tar.gz")
SIGNATURE = Path("/opt/vega/update.tar.gz.sig")
STATE = Path("/var/lib/vega")
SLOTS = STATE / "releases" / __version__
LIMIT = 64 * 1024**2
WEB = {"index.html", "app.js", "styles.css", "manifest.webmanifest", "icon.svg",
       "icon-192.png", "icon-512.png", "sw.js"}


def version(text: str) -> tuple[int, ...]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-rc(\d+))?", text)
    if not match:
        raise ValueError("Invalid version")
    return (*map(int, match.groups()[:3]), int(match[4]) if match[4] else 10**9)


def provisioned() -> bool:
    return all(p.is_file() for p in (KEY, ARCHIVE, SIGNATURE))


def check_signature(archive: Path, key: Path, signature: Path) -> None:
    if not 0 < archive.stat().st_size <= LIMIT or signature.stat().st_size != 64:
        raise ValueError("Unexpected update size")
    subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-rawin", "-inkey", str(key),
                    "-sigfile", str(signature), "-in", str(archive)], check=True, timeout=30)


def extract(archive: Path, directory: Path, current: str) -> str:
    seen = set()
    remaining = LIMIT
    with tarfile.open(archive, "r|gz") as src:
        for i, member in enumerate(src):
            remaining -= member.size
            if i > 512 or remaining < 0 or not member.isfile() or member.size < 0:
                raise ValueError("Invalid update entry")
            root, _, name = member.name.partition("/")
            if not i:
                target = root.removeprefix("vega-")
                if not version(current) < version(target) < (2, 0, 0, 0):
                    raise ValueError("Incompatible or old release")
            if root != "vega-" + target or name in seen or ".." in name.split("/"):
                raise ValueError("Invalid update path")
            seen.add(name)
            if name == "packaging/app-abi":
                if src.extractfile(member).read() != b"1\n":
                    raise ValueError("Full installation required")
                continue
            if not (re.fullmatch(r"backend/vega/[a-z_0-9]+\.py", name)
                    or name in {"frontend/" + f for f in WEB}):
                continue
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = src.extractfile(member).read()
            if name.endswith(".py"):
                compile(data, name, "exec")
            with path.open("xb") as dest:
                dest.write(data)
                dest.flush()
                os.fsync(dest.fileno())
    required = {"frontend/" + f for f in WEB} | {"packaging/app-abi",
        "backend/vega/__init__.py", "backend/vega/__main__.py", "backend/vega/web.py"}
    if not required <= seen or f'__version__ = "{target}"' not in (
            directory / "backend/vega/__init__.py").read_text("utf8"):
        raise ValueError("Incomplete update")
    return target


def slot(pointer: Path) -> Path | None:
    if pointer.is_file():
        name = pointer.read_text().strip()
        if re.fullmatch(r"slot-[a-z0-9_]+", name) and (pointer.parent/name/"version").is_file():
            return pointer.parent/name
    return None


def select(slots: Path) -> Path | None:
    # Consume a trial once. A crash or reboot before commit selects the old version.
    pending = slots / "trial"
    if pending.exists():
        pending.replace(slots / "attempt")
        trial = slot(slots / "attempt")
        if trial:
            return trial
    return slot(slots / "current")


def launch() -> None:
    chosen = select(SLOTS)
    if chosen:
        os.chdir(chosen / "app/backend")
        os.environ["VEGA_WEB_DIR"] = str(chosen / "app/frontend")
        os.environ["PYTHONPATH"] = str(chosen / "app/backend")
    os.execv(sys.executable, [sys.executable, "-m", "vega"])


def service(action: str) -> None:
    subprocess.run(["systemctl", "--user", action, "vega.service"], check=True, timeout=40)


def healthy(target: str) -> bool:
    port = int(os.environ.get("VEGA_PORT", "8080"))
    for _ in range(45):
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/health?ready=1", timeout=1) as resp:
                data = json.load(resp)
                if data.get("version") == target and data.get("ready") is True:
                    return True
        except (OSError, ValueError):
            pass
        time.sleep(1)
    return False


def apply() -> None:
    if not provisioned():
        raise ValueError("Missing update or public key")
    previous = slot(SLOTS / "current")
    current = (previous / "version").read_text() if previous else __version__
    files = [p for p in STATE.iterdir() if p.is_file() and
             (p.name in ("state.json", "queue.json") or p.name.startswith("collection.sqlite"))]
    if shutil.disk_usage(STATE).free < LIMIT*3 + sum(p.stat().st_size for p in files):
        raise ValueError("Not enough disk space")
    SLOTS.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=SLOTS) as tmp:
        payload = Path(tmp)/"release"
        if ARCHIVE.stat().st_size > LIMIT:
            raise ValueError("Update too large")
        shutil.copyfile(ARCHIVE, payload)
        check_signature(payload, KEY, SIGNATURE)
        staging = Path(tmp)/"stage"
        target = extract(payload, staging, current)
        directory = Path(tempfile.mkdtemp(prefix="slot-", dir=SLOTS))
        staging.replace(directory / "app")
    backup = directory / "backup"
    backup.mkdir(mode=0o700)
    try:
        service("stop")
        for path in STATE.iterdir():
            if path.is_file() and (path.name in ("state.json", "queue.json") or
                                   path.name.startswith("collection.sqlite")):
                shutil.copy2(path, backup / path.name)
        atomic_write(directory / "version", target)
        atomic_write(SLOTS / "trial", directory.name)
        service("start")
        if not healthy(target):
            raise RuntimeError("Trial did not start")
        atomic_write(SLOTS / "current", directory.name)
    except Exception:
        if (SLOTS / "trial").exists():
            (SLOTS / "trial").replace(SLOTS / "failed")
        service("restart")
        raise


if __name__ == "__main__":
    if sys.argv[1:] == ["launch"]:
        launch()
    elif sys.argv[1:] == ["apply"]:
        apply()
    else:
        raise SystemExit("Use launch or apply")
