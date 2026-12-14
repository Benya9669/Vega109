"""Vega OTA worker. Only the local, pinned release signer may supply system files."""
from __future__ import annotations

import fcntl
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

BASE = Path("/var/lib/vega-ota")
JOURNAL = BASE / "trial.json"
JOB = Path("/run/vega-ota-job.json")
KEY = Path("/etc/vega/ota.pub")
HISTORY = Path("/opt/vega/ota-history.json")
MARKER = Path("/opt/vega/backend/vega/__init__.py")
PORT = int(os.environ.get("VEGA_PORT", "8080"))
LIMIT = 64 * 1024**2
REPO = "Benya9669/Vega109"
ENV = {"PATH":"/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL":"C.UTF-8", "DEBIAN_FRONTEND":"noninteractive"}
STAGES = {"pending","download","verify","packages","trial","rollback-running"}


def version(text: str) -> tuple:
    m = re.fullmatch(r"1\.(\d{1,5})\.(\d{1,5})(?:-rc(\d{1,6}))?",text)
    if not m:
        raise ValueError("Invalid system release")
    return int(m[1]), int(m[2]), int(m[3]) if m[3] else 10**9


def code_version(path: Path) -> str:
    match = re.search(r'^__version__ = "([^"]+)"$',path.read_text("utf8"),re.M)
    if not match:
        raise ValueError("Missing version")
    return match[1]


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path: Path, data: dict, mode=0o600) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent,delete=False) as tmp:
        json.dump(data,tmp)
        tmp.flush()
        os.fchmod(tmp.fileno(),mode)
        os.fsync(tmp.fileno())
    os.replace(tmp.name,path)
    sync_dir(path.parent)


def status(stage: str, target: str) -> None:
    atomic(JOB, {"target":target,"stage":stage,"time":int(time.time()),"system":True},0o644)


def run(*args, timeout=60, **kwargs):
    return subprocess.run(args,check=True,timeout=timeout,env=ENV,**kwargs)


def user(*args) -> None:
    runtime = "/run/user/"+str(pwd.getpwnam("vega").pw_uid)
    run("runuser","-u","vega","--","env","XDG_RUNTIME_DIR="+runtime,
        "DBUS_SESSION_BUS_ADDRESS=unix:path="+runtime+"/bus","systemctl","--user",*args)


def download(target: str, dest: Path) -> None:
    version(target)
    url = f"https://github.com/{REPO}/releases/download/v{target}/vega-{target}.tar.gz"
    for suffix,limit in ((".sig",64),("",LIMIT)):
        # No privileged network process and no writable staging path supplied by Vega.
        with (dest/("payload"+suffix)).open("xb") as out:
            run("runuser","-u","vega","--","curl","-q","-fsSL","--proto","=https",
                "--proto-redir","=https","--max-redirs","4","--max-time","120",
                "--max-filesize",str(limit),url+suffix,stdout=out,timeout=130)


def verify(dest: Path, key: Path) -> None:
    archive, sig = dest/"payload", dest/"payload.sig"
    if not 0 < archive.stat().st_size <= LIMIT or sig.stat().st_size != 64:
        raise ValueError("Invalid OTA size")
    run("openssl","pkeyutl","-verify","-rawin","-pubin","-inkey",str(key),
        "-in",str(archive),"-sigfile",str(sig),timeout=30)


def unpack(dest: Path, target: str) -> Path:
    version(target)
    root = dest/"new"
    root.mkdir()
    prefix = "vega-"+target+"/"
    remaining = LIMIT
    with tarfile.open(dest/"payload","r|gz") as archive:
        for index, item in enumerate(archive):
            remaining -= item.size
            name = item.name[len(prefix):]
            if (not item.name.startswith(prefix) or not item.isfile() or item.size < 0
                    or remaining < 0 or index >= 768 or not name
                    or any(p in {"",".",".."} for p in name.split("/")) or "\\" in name):
                raise ValueError("Invalid OTA archive")
            path = root/name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                shutil.copyfileobj(archive.extractfile(item),out)
            if name.startswith("backend/vega/") and name.endswith(".py"):
                compile(path.read_bytes(),name,"exec")
    if (code_version(root/"backend/vega/__init__.py") != target
            or (root/"packaging/system-abi").read_bytes() != b"1\n"
            or (root/"packaging/vega-update.pub").read_bytes() != KEY.read_bytes()):
        raise ValueError("Wrong release identity or incompatible OTA")
    for name in ("backend/vega/__main__.py","frontend/index.html","frontend/app.js",
                 "frontend/styles.css","packaging/ota.py","packaging/control.py"):
        if not (root/name).is_file():
            raise ValueError("Incomplete OTA")
    return root


def dependencies(root: Path) -> None:
    # Only the verified release defines the package list. Preserve the TUI selection.
    listing = run("bash","-eu","-c",
        'source packaging/install-modules.sh; module_request=; read_modules; plan_modules; printf "%s\\n" "${packages[@]}"',
        cwd=root,stdout=subprocess.PIPE,text=True).stdout.splitlines()
    if not listing or any(not re.fullmatch(r"[a-z0-9][a-z0-9.+-]*",p) for p in listing):
        raise ValueError("Invalid installer dependencies")
    installed = run("dpkg-query","-W","-f=${Package} ${db:Status-Status}\\n",
                    stdout=subprocess.PIPE,text=True).stdout.splitlines()
    missing = [p for p in listing if p+" installed" not in installed]
    if missing:
        run("apt-get","-o","Acquire::Retries=2","-o","APT::Update::Error-Mode=any","update",timeout=None)
        run("apt-get","-o","DPkg::Lock::Timeout=60","-o","Dpkg::Options::=--force-confold",
            "install","-y","--no-install-recommends","--no-remove","--no-upgrade",*missing,timeout=None)


def targets(root: Path) -> dict[Path,tuple[Path,int]]:
    pack = root/"packaging"
    units = pack/"systemd"
    result = {}
    def add(src: Path, dest: str, mode=0o644):
        if not src.is_file():
            raise ValueError("Missing OTA component: "+src.name)
        if src.suffix == ".py":
            compile(src.read_bytes(),str(src),"exec")
        result[Path(dest)] = (src,mode)

    for folder,dest in (("backend/vega","/opt/vega/backend/vega"),("frontend","/usr/share/vega/www")):
        for p in (root/folder).rglob("*"):
            if p.is_file():
                add(p,dest+"/"+str(p.relative_to(root/folder)))
    for name in ("README.md","DESIGN.md"):
        add(root/name,"/opt/vega/"+name)
    add(pack/"control.py","/opt/vega/control.py")
    add(pack/"ota.py","/usr/local/lib/vega-ota.py")
    for name in ("panel","vega_local","vega_tft","vega_mqtt"):
        add(pack/(name+".py"),"/opt/vega/panel/"+name+".py")
    for name in ("soak","usb","oled","status","restart","logs","ldac"):
        add(root/"scripts"/("vega-"+name),"/usr/local/bin/vega-"+name,0o755)
    kit = ("packaging/install-modules.sh","packaging/module-setup.sh","packaging/add-module.sh",
           "packaging/wireplumber/99-vega.conf","packaging/avahi/vega.service","scripts/vega-mdns",
           "dist/vega-ldac-pipewire-1.6.9-arm64.tgz")
    for name in kit:
        add(root/name,"/opt/vega/modules/"+name)
    for name in ("vega-bt-agent.service","vega-smb-mount.service","vega-smb-mount.path"):
        add(units/name,"/opt/vega/modules/packaging/systemd/"+name)
        if Path("/etc/systemd/system",name).is_file():
            add(units/name,"/etc/systemd/system/"+name)
    uid = str(pwd.getpwnam("vega").pw_uid)
    for group,names in (
        ("user",("vega.service","vega-update.service","vega-mqtt.service","vega-panel.service")),
        ("system",("vega-control.socket","vega-control@.service","vega-add-module.service",
                   "vega-ota.service","vega-ota-recover.service"))):
        for name in names:
            src = units/name
            src.write_text(src.read_text().replace("VEGA_PORT=8080",f"VEGA_PORT={PORT}").replace("@VEGA_UID@",uid))
            add(src,"/etc/systemd/"+group+"/"+name)
    generator = "/etc/systemd/user-generators/vega-user-audio-generator"
    if Path(generator).is_file():
        add(units/"vega-user-audio-generator",generator,0o755)
    wp = "/etc/wireplumber/wireplumber.conf.d/99-vega.conf"
    if Path(wp).is_file():
        add(pack/"wireplumber/99-vega.conf",wp)
    for suffix in ("",".paused"):
        path = "/etc/avahi/services/vega.service"+suffix
        if Path(path).is_file():
            src = root/("avahi"+suffix)
            src.write_text((pack/"avahi/vega.service").read_text().replace("<port>8080</port>",f"<port>{PORT}</port>"))
            add(src,path)
    return result


def replace_file(src: Path, path: Path, mode: int) -> None:
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        with src.open("rb") as stream:
            shutil.copyfileobj(stream,out)
        out.flush()
        os.fchmod(out.fileno(),mode)
        os.fsync(out.fileno())
    os.replace(out.name,path)
    sync_dir(path.parent)


def backup(files: dict, target: str) -> None:
    saved = Path(tempfile.mkdtemp(dir=BASE,prefix="before-"+target+"-"))
    records = []
    for index,path in enumerate(files):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Unexpected OTA destination")
        mode = None
        if path.is_file():
            mode = path.stat().st_mode & 0o777
            replace_file(path,saved/str(index),0o600)
        records.append([str(path),mode])
    # Retain a root-only manifest so the next release can restore a verified trial.
    txn = {"saved":saved.name,"target":target,"records":records}
    if MARKER in files:
        txn["previous"] = code_version(MARKER)
        version(txn["previous"])
    atomic(saved/"manifest.json",txn)
    atomic(JOURNAL,txn)


def reload_services() -> None:
    run("systemctl","daemon-reload")
    user("daemon-reload")
    for unit in ("vega-bt-agent.service","vega-smb-mount.path"):
        if Path("/etc/systemd/system",unit).is_file():
            # Do not keep the main player offline while an auxiliary unit stops.
            run("systemctl","--no-block","try-restart",unit)
    user("restart","wireplumber.service")
    user("start","vega.service")


def restore(boot=False) -> None:
    txn = json.loads(JOURNAL.read_text())
    target = txn["target"]
    status("rollback-running",target)
    if not boot:
        user("stop","vega.service")
    for index,(dest,mode) in enumerate(txn["records"]):
        path = Path(dest)
        if mode is None:
            path.unlink(missing_ok=True)
        else:
            replace_file(BASE/txn["saved"]/str(index),path,mode)
    if boot:
        run("systemctl","daemon-reload")
    else:
        reload_services()
    JOURNAL.unlink()
    sync_dir(BASE)
    status("rollback",target)


def healthy(target: str) -> bool:
    for _ in range(40):
        con = http.client.HTTPConnection("127.0.0.1",PORT,timeout=2)
        try:
            con.request("GET","/api/health?ready=1")
            res = con.getresponse()
            data = json.loads(res.read(2048))
            if res.status == 200 and data.get("ready") is True and data.get("version") == target:
                return True
        except (OSError,ValueError,http.client.HTTPException):
            pass
        finally:
            con.close()
        time.sleep(1)
    return False


def remember(txn: dict, manual: bool) -> None:
    try:
        history = json.loads(HISTORY.read_text())["history"]
    except FileNotFoundError:
        history = []
    row = {"previous":txn["previous"],"target":txn["target"],"manual":manual,"time":int(time.time())}
    # The root-only manifest holds paths. Publish versions only.
    atomic(BASE/"last.json",txn)
    atomic(HISTORY,{"history":[row,*history[:9]]},0o644)


def previous_files(target: str, current: str) -> dict:
    txn = json.loads((BASE/"last.json").read_text())
    row = json.loads(HISTORY.read_text())["history"][0]
    if (row["manual"] or row["target"] != current or row["previous"] != target
            or txn["target"] != current or txn["previous"] != target or version(target) >= version(current)):
        raise ValueError("No matching rollback")
    saved = BASE/txn["saved"]
    if saved.parent != BASE or saved.is_symlink() or json.loads((saved/"manifest.json").read_text()) != txn:
        raise ValueError("Invalid backup manifest")
    files = {}
    for index,(dest,mode) in enumerate(txn["records"]):
        src = saved/str(index) if mode is not None else None
        if src and (not src.is_file() or src.is_symlink()):
            raise ValueError("Incomplete backup")
        files[Path(dest)] = (src,mode)
    if code_version(files[MARKER][0]) != target:
        raise ValueError("Invalid backup version")
    return files


def deploy(files: dict, target: str, manual: bool = False) -> None:
    backup(files,target)
    try:
        user("stop","vega.service")
        for path,(src,mode) in files.items():
            if src is None and manual:
                path.unlink(missing_ok=True)
                sync_dir(path.parent)
            else:
                replace_file(src,path,mode)
        reload_services()
        if not healthy(target):
            raise RuntimeError("New Vega service failed readiness check")
        if MARKER in files:
            remember(json.loads(JOURNAL.read_text()),manual)
    except Exception:
        restore()
        raise
    JOURNAL.unlink()
    sync_dir(BASE)
    status("installed",target)


def apply() -> None:
    job = json.loads(JOB.read_text())
    target = job["target"]
    manual = job.get("rollback") is True
    current = code_version(MARKER)
    if job["stage"] != "pending" or (not manual and version(target) <= version(current)):
        raise ValueError("Stale system update")
    if JOURNAL.exists() or not KEY.is_file() or KEY.is_symlink() or KEY.stat().st_uid or KEY.stat().st_mode & 0o022:
        raise ValueError("Check trust and recovery state")
    BASE.mkdir(mode=0o700,parents=True,exist_ok=True)
    if min(shutil.disk_usage(p).free for p in (BASE,MARKER.parent,"/usr","/etc")) < 4*LIMIT:
        raise ValueError("Insufficient space for rollback")
    if manual:
        files = previous_files(target,current)
        status("rollback-running",target)
        deploy(files,target,manual=True)
        return
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        dest=Path(folder)
        status("download",target)
        download(target,dest)
        status("verify",target)
        verify(dest,KEY)
        root = unpack(dest,target)
        files = targets(root)
        status("packages",target)
        dependencies(root)
        status("trial",target)
        deploy(files,target)


def main(action: str) -> None:
    with open("/run/vega-control.lock","w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "apply":
            apply()
        elif action == "recover" and JOURNAL.exists():
            restore(boot=True)
        elif action == "finish" and JOB.exists():
            job = json.loads(JOB.read_text())
            if JOURNAL.exists():
                restore()
            elif job["stage"] in STAGES:
                status("failed",job["target"])


if __name__ == "__main__":
    main(sys.argv[1])
