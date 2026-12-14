"""Release discovery, system OTA status and legacy unprivileged app updates."""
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
import threading
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from . import __version__
from .state import atomic_write

OTA_KEY = Path("/etc/vega/ota.pub")
HISTORY = Path("/opt/vega/ota-history.json")
OTA_JOB = Path("/run/vega-ota-job.json")
KEY = Path("/etc/vega-update.pub")
ARCHIVE = Path("/opt/vega/update.tar.gz")
SIGNATURE = Path("/opt/vega/update.tar.gz.sig")
STATE = Path("/var/lib/vega")
SLOTS = STATE / "releases" / __version__
LIMIT = 64 * 1024**2
WEB = {"index.html", "app.js", "styles.css", "manifest.webmanifest", "icon.svg",
       "icon-192.png", "icon-512.png", "sw.js", "fonts/arimo-400.ttf",
       "fonts/arimo-700.ttf", "fonts/gelasio-700.ttf", "fonts/arimo-OFL.txt",
       "fonts/gelasio-OFL.txt"}


def version(text: str) -> tuple[int, ...]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-rc(\d+))?", text)
    if not match:
        raise ValueError("Invalid version")
    return (*map(int, match.groups()[:3]), int(match[4]) if match[4] else 10**9)


REPO = "Benya9669/Vega109"
HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}


class _ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.netloc not in HOSTS:
            raise ValueError("Unexpected release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url: str, limit: int, dest: Path | None = None) -> bytes:
    req = Request(url, headers={"User-Agent": "Vega109/" + __version__})
    end = time.monotonic() + 80
    with build_opener(_ReleaseRedirect()).open(req, timeout=12) as res:
        if not dest:
            data = res.read(limit + 1)
            if len(data) > limit:
                raise ValueError("Oversized metadata")
            return data
        with dest.open("xb") as out:
            while chunk := res.read(65536):
                limit -= len(chunk)
                if limit < 0 or time.monotonic() > end:
                    raise ValueError("Update limit exceeded")
                out.write(chunk)
    return b""


def select_release(rows: list, current: str, testing: bool) -> str:
    best = current
    for row in rows:
        if not isinstance(row, dict) or row.get("draft"):
            continue
        tag = str(row.get("tag_name", ""))
        if not re.fullmatch(r"v1\.\d{1,5}\.\d{1,5}(?:-rc\d{1,6})?", tag):
            continue
        if not testing and (row.get("prerelease") or "-rc" in tag):
            continue
        name = f"vega-{tag[1:]}.tar.gz"
        assets = {x.get("name") for x in row.get("assets", []) if isinstance(x, dict)}
        if {name, name + ".sig"} <= assets and version(tag[1:]) > version(best):
            best = tag[1:]
    return best if best != current else ""


_release_lock = threading.Lock()
_release_cache = {}


def feed_release(current: str, testing: bool) -> str:
    feed = _fetch(f"https://github.com/{REPO}/releases.atom", 512*1024).decode("utf8")
    tags = re.findall(r"<id>tag:github\.com,2008:Repository/\d+/v(1\.\d{1,5}\.\d{1,5}(?:-rc\d{1,6})?)</id>",feed)
    if not tags:
        raise ValueError("Invalid release feed")
    candidates = [t for t in tags if (testing or "-rc" not in t) and version(t)>version(current)]
    if not candidates:
        return ""
    target = max(candidates,key=version)
    # Only use a tag to build a URL under the fixed repository. The system service
    # verifies the actual signature independently before touching installed files.
    url = f"https://github.com/{REPO}/releases/download/v{target}/vega-{target}.tar.gz.sig"
    if len(_fetch(url,64)) != 64:
        raise ValueError("No complete signature")
    return target


def releases(testing: bool) -> dict:
    with _release_lock:
        expires, latest = _release_cache.get(testing,(0,""))
        if expires <= time.monotonic():
            try:
                latest = feed_release(__version__,testing)
            except (OSError,ValueError):
                data = json.loads(_fetch(f"https://api.github.com/repos/{REPO}/releases?per_page=50",2*1024**2))
                if not isinstance(data,list):
                    raise ValueError("Invalid release list")
                latest = select_release(data,__version__,testing)
            _release_cache[testing] = time.monotonic()+60,latest
    return {"current": __version__, "latest": latest,
            "trusted": OTA_KEY.is_file() or KEY.is_file(), "system": OTA_KEY.is_file(), "local": provisioned(), "testing": testing}


def progress(stage: str, target: str = "") -> None:
    atomic_write(STATE / "update-status.json", json.dumps({"stage": stage, "target": target,
                                                         "time": int(time.time())}))


def status() -> dict:
    result = {"current": __version__, "trusted": OTA_KEY.is_file() or KEY.is_file(), "system": OTA_KEY.is_file(), "local": provisioned()}
    try:
        job = json.loads((STATE / "update-status.json").read_text())
        result["job"] = {k: job[k] for k in ("stage", "target", "time")}
    except (OSError, ValueError, KeyError, TypeError):
        result["job"] = None
    try:
        job = json.loads(OTA_JOB.read_text())
        if job.get("system") and (not result["job"] or job["time"] >= result["job"]["time"]):
            result["job"] = {k:job[k] for k in ("stage","target","time","system")}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        pass
    result["history"] = []
    result["rollback"] = ""
    try:
        rows = json.loads(HISTORY.read_text())["history"][:10]
        for row in rows:
            version(row["target"])
            version(row["previous"])
            result["history"].append({k:row[k] for k in ("previous","target","manual","time")})
        if rows and rows[0]["target"] == __version__ and not rows[0]["manual"] and OTA_KEY.is_file():
            result["rollback"] = rows[0]["previous"]
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        pass
    return result


def provisioned() -> bool:
    return all(p.is_file() for p in (KEY, ARCHIVE, SIGNATURE))


def check_signature(archive: Path, key: Path, signature: Path) -> None:
    if not 0 < archive.stat().st_size <= LIMIT or signature.stat().st_size != 64:
        raise ValueError("Unexpected update size")
    subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-rawin", "-inkey", str(key),
                    "-sigfile", str(signature), "-in", str(archive)], check=True, timeout=30)


def extract(archive: Path, directory: Path, current: str) -> str:
    seen = set()
    target = ""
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


def apply(requested: str = "") -> None:
    if requested and (not re.fullmatch(r"1\.\d{1,5}\.\d{1,5}(?:-rc\d{1,6})?", requested) or not KEY.is_file()):
        raise ValueError("Invalid update request")
    if not requested and not provisioned():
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
        signature = SIGNATURE
        if requested:
            if version(requested) <= version(current):
                raise ValueError("Old release")
            progress("download", requested)
            base = f"https://github.com/{REPO}/releases/download/v{requested}/vega-{requested}.tar.gz"
            signature = Path(tmp)/"release.sig"
            _fetch(base + ".sig", 64, signature)
            _fetch(base, LIMIT, payload)
        else:
            if ARCHIVE.stat().st_size > LIMIT:
                raise ValueError("Update too large")
            shutil.copyfile(ARCHIVE, payload)
        progress("verify", requested)
        check_signature(payload, KEY, signature)
        staging = Path(tmp)/"stage"
        target = extract(payload, staging, current)
        if requested and target != requested:
            raise ValueError("Wrong release")
        directory = Path(tempfile.mkdtemp(prefix="slot-", dir=SLOTS))
        staging.replace(directory / "app")
    backup = directory / "backup"
    backup.mkdir(mode=0o700)
    try:
        progress("trial", target)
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
        progress("rollback", target)
        raise
    progress("installed", target)


if __name__ == "__main__":
    if sys.argv[1:] == ["launch"]:
        launch()
    elif sys.argv[1:] == ["apply"]:
        pending = STATE / "update-request"
        requested = pending.read_text().strip() if pending.exists() else ""
        pending.unlink(missing_ok=True)
        try:
            apply(requested)
        except Exception as exc:
            if (status().get("job") or {}).get("stage") != "rollback":
                progress("failed", requested)
            raise SystemExit("Vega update failed: " + type(exc).__name__) from None
    else:
        raise SystemExit("Use launch or apply")
