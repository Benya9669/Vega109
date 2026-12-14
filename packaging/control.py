"""Root side of the Vega settings socket. No client-supplied paths or commands."""
import fcntl
import hashlib
import http.client
import shutil
import json
import os
from pathlib import Path
import pwd
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time

ETC = Path("/etc/vega")
FLAGS = ETC / "disabled.conf"
ANNOUNCE = Path("/etc/avahi/services/vega.service")
BASE = {"yandex","nextcloud","usb","webdav","radio","podcast","spotify","convolution"}
OPTIONAL = {"bluetooth","smb","airplay","dlna","ldac","mdns","panel","mqtt","oled"}


def names(path: Path, field: str) -> set[str]:
    if not path.exists():
        return set()
    value = path.read_text().strip()
    if not re.fullmatch(field + "=[a-z,]*", value):
        raise ValueError("Повреждён список модулей")
    return set(filter(None, value.partition("=")[2].split(",")))


def atomic_file(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.chmod(file.name, 0o644)
    os.replace(file.name, path)


def store(disabled: set[str]) -> None:
    atomic_file(FLAGS,"VEGA_DISABLED=" + ",".join(sorted(disabled)) + "\n")


def command(*args, data=None, timeout=12) -> None:
    subprocess.run(args, input=data, timeout=timeout, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})


def user(*args, timeout=12) -> None:
    run = "/run/user/" + str(pwd.getpwnam("vega").pw_uid)
    command("runuser","-u","vega","--","env","XDG_RUNTIME_DIR="+run,
            "DBUS_SESSION_BUS_ADDRESS=unix:path="+run+"/bus","systemctl","--user",*args,timeout=timeout)


def hardware(installed: set[str], disabled: set[str], changed: set[str], offline=False) -> None:
    if "mdns" in changed and "mdns" in installed:
        saved = ANNOUNCE.with_suffix(".service.paused")
        before, after = (ANNOUNCE,saved) if "mdns" in disabled else (saved,ANNOUNCE)
        if before.is_file() and not before.is_symlink():
            os.replace(before,after)
    if "bluetooth" in changed and "bluetooth" in installed:
        folder = "/var/lib/vega/.config/wireplumber/wireplumber.conf.d"
        path = folder+"/zz-vega-no-bt.conf"
        as_user = ("runuser","-u","vega","--")
        command(*as_user,"mkdir","-p",folder)
        if "bluetooth" in disabled:
            command(*as_user,"tee",path,data=b"wireplumber.profiles = { main = { monitor.bluez = disabled } }\n")
        elif os.path.isfile(path):
            command(*as_user,"unlink",path)
    if offline:
        return
    for name, units in (("bluetooth",["vega-bt-agent.service"]),
                        ("smb",["vega-smb-mount.path","vega-smb-mount.service"])):
        if name in installed and name in changed:
            if name in disabled:
                command("systemctl","stop",*units)
            else:
                command("systemctl","start",units[0])
    if changed & {"bluetooth","ldac"}:
        user("daemon-reload")
        user("restart","wireplumber.service")
    for name in ("panel","mqtt"):
        if name in installed and name in changed:
            unit = "vega-"+name+".service"
            if name in disabled:
                user("stop",unit)
            elif (ETC/(name+".conf")).is_file() and (ETC/"controller.key").is_file():
                user("enable",unit)


def configure(request: dict) -> dict:
    installed = BASE | (names(ETC/"modules.conf","VEGA_MODULES") & OPTIONAL)
    disabled = names(FLAGS, "VEGA_DISABLED")
    changes = request.get("changes")
    if (not isinstance(changes,dict) or not changes or not set(changes) <= installed
            or any(type(flag) is not bool for flag in changes.values())):
        raise ValueError("Проверьте установленные модули")
    if sorted(disabled) != request.get("previous"):
        raise ValueError("Состав изменён в другой вкладке. Откройте настройки заново.")
    updated = (disabled - changes.keys()) | {key for key,flag in changes.items() if not flag}
    if changes.get("ldac") and ("bluetooth" in updated or "bluetooth" not in installed):
        raise ValueError("Для LDAC нужен Bluetooth")
    changed = updated ^ disabled
    store(updated)
    try:
        hardware(installed, updated, changed)
    except Exception:
        store(disabled)
        hardware(installed, disabled, changed)
        raise
    return {"ok":True,"restart":True}


KIT = Path("/opt/vega/modules/packaging/add-module.sh")
JOB = Path("/run/vega-module-job.json")
OTA_JOB = Path("/run/vega-ota-job.json")
LOCK = Path("/run/vega-control.lock")
INSTALLABLE = OPTIONAL | {"spotify"}
ACTIVE = {"pending", "refresh", "packages", "setup", "restart"}
ENV = {"PATH":"/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL":"C.UTF-8"}


def job() -> dict:
    if not JOB.exists():
        return {}
    return json.loads(JOB.read_text())


def progress(module: str, stage: str, ticket: str = "") -> None:
    atomic_file(JOB, json.dumps({"module":module, "stage":stage, "ticket":ticket}))


def plan(module: str) -> dict:
    if not isinstance(module, str) or module not in INSTALLABLE:
        raise ValueError("Этот модуль нельзя установить из панели")
    installed = names(ETC/"modules.conf","VEGA_MODULES")
    disabled = names(FLAGS, "VEGA_DISABLED")
    if "core" not in installed or not installed <= OPTIONAL | {"core"}:
        raise ValueError("Проверьте список модулей на плате")
    if module in installed or (module == "spotify" and shutil.which("librespot", path=ENV["PATH"])):
        raise ValueError("Модуль уже установлен. Откройте настройки заново.")
    if module == "airplay" and (ETC/"keep-system-airplay").exists():
        raise ValueError("При установке выбран отдельный системный AirPlay")
    if module == "ldac":
        if "bluetooth" not in installed - disabled:
            raise ValueError("Сначала установите и включите Bluetooth")
        if subprocess.run(["/usr/local/bin/vega-ldac","--compatible"],env=ENV,timeout=8,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
            raise ValueError("Для LDAC нужны ARM64 и PipeWire с модулем Bluetooth версии 1.6.9")
    raw = subprocess.check_output(["/bin/bash",str(KIT),"plan",module],env=ENV,timeout=8)
    packages = raw.decode("ascii").splitlines()
    if not packages or any(not re.fullmatch(r"[a-z0-9][a-z0-9.+-]*", p) for p in packages):
        raise ValueError("Недоступен план установки")
    digest = json.dumps([module, packages, sorted(installed), sorted(disabled)])
    return {"ok":True, "module":module, "packages":packages,
            "ticket":hashlib.sha256(digest.encode()).hexdigest()}


def enqueue(request: dict) -> dict:
    info = plan(request.get("module"))
    if info["ticket"] != request.get("ticket"):
        raise ValueError("Состав изменился. Проверьте план ещё раз.")
    module = info["module"]
    progress(module,"pending",info["ticket"])
    try:
        command("systemctl","--no-block","start","vega-add-module.service")
    except (OSError,subprocess.SubprocessError):
        progress(module,"failed-pending")
        raise
    return {"ok":True, "started":True}


def wait_for_vega(port: int) -> None:
    for _ in range(30):
        conn = http.client.HTTPConnection("127.0.0.1",port,timeout=2)
        try:
            conn.request("GET","/api/health?ready=1")
            res = conn.getresponse()
            if res.status == 200 and json.loads(res.read(2048)).get("ready") is True:
                return
        except (OSError,ValueError,http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(1)
    raise RuntimeError("Vega did not start")


def install_module() -> None:
    # Called by the system unit after the socket has released its lock.
    current = job()
    if current.get("stage") != "pending":
        raise ValueError("Нет ожидающей установки")
    module = current["module"]
    if current["ticket"] != plan(module)["ticket"]:
        raise ValueError("План изменился")
    port = int(os.environ.get("VEGA_PORT","8080"))
    for stage in ("refresh","packages","setup"):
        progress(module,stage)
        subprocess.run(["/bin/bash",str(KIT),stage,module],check=True,
                       env={**ENV,"VEGA_PORT":str(port)})
    # Commit the selection only after APT and module-specific checks succeeded.
    path = ETC/"modules.conf"
    original = path.read_text()
    disabled = names(FLAGS,"VEGA_DISABLED")
    installed = names(path,"VEGA_MODULES")
    progress(module,"restart")
    try:
        if module in OPTIONAL:
            atomic_file(path, original.strip()+","+module+"\n")
        store(disabled - {module})
        hardware(installed | {module},disabled - {module},{module})
        user("restart","vega.service",timeout=35)
        wait_for_vega(port)
    except Exception:
        atomic_file(path,original)
        store(disabled)
        try:
            hardware(installed | {module},disabled | {module},{module})
        finally:
            user("restart","vega.service",timeout=35)
        raise
    progress(module,"done")


def finish_job() -> None:
    current = job()
    if current.get("stage") in ACTIVE:
        progress(current["module"], "failed-"+current["stage"])


def execute(request: dict) -> dict:
    if not isinstance(request, dict):
        raise ValueError("Ожидается команда Vega")
    if job().get("stage") in ACTIVE:
        raise ValueError("Дождитесь окончания установки")
    if OTA_JOB.exists() and json.loads(OTA_JOB.read_text()).get("stage") in (
            "pending","download","verify","packages","trial","rollback-running"):
        raise ValueError("Дождитесь завершения обновления")
    if request.get("action") in ("ota","rollback"):
        target = request.get("version")
        if (not isinstance(target,str) or not re.fullmatch(r"1\.\d{1,5}\.\d{1,5}(?:-rc\d{1,6})?",target)
                or not (ETC/"ota.pub").is_file()):
            raise ValueError("Проверьте версию и ключ OTA")
        info = {"stage":"pending","target":target,"time":int(time.time()),"system":True}
        if request["action"] == "rollback":
            info["rollback"] = True
        atomic_file(OTA_JOB,json.dumps(info))
        try:
            command("systemctl","--no-block","start","vega-ota.service")
        except (OSError,subprocess.SubprocessError):
            atomic_file(OTA_JOB,json.dumps({**info,"stage":"failed"}))
            raise
        return {"ok":True,"started":True}
    if request.get("action") == "plan":
        return plan(request.get("module"))
    if request.get("action") == "install":
        return enqueue(request)
    if request.get("action") == "restart":
        return {"ok":True,"restart":True}
    if request.get("action") == "modules":
        return configure(request)
    if request.get("action") in ("reboot","poweroff"):
        if not (ETC/"allow-power").is_file():
            raise ValueError("Управление питанием не разрешено на плате")
        return {"ok":True,"power":request["action"]}
    raise ValueError("Неизвестная команда")


def main() -> None:
    if sys.argv[1:] == ["reconcile"]:
        hardware(names(ETC/"modules.conf","VEGA_MODULES"),names(FLAGS,"VEGA_DISABLED"),{"mdns","bluetooth"},True)
        return
    with socket.fromfd(0, socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != pwd.getpwnam("vega").pw_uid:
            raise PermissionError("Invalid local user")
        peer.settimeout(8)
        raw = peer.makefile("rb").readline(4097)
    with open(LOCK,"w") as lock:
        if len(raw)>4096 or not raw.endswith(b"\n"):
            raise ValueError("Слишком большой запрос")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = execute(json.loads(raw))
        # Queue the restart even if the remote has already disconnected.
        try:
            print(json.dumps(result),flush=True)
        except BrokenPipeError:
            pass
        if result.get("restart") or result.get("power"):
            time.sleep(1)
            if result.get("power"):
                command("systemctl","--no-block",result["power"])
            else:
                user("--no-block","restart","vega.service")


if __name__ == "__main__":
    if sys.argv[1:] in (["install"], ["finish"]):
        with open(LOCK,"w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if sys.argv[1] == "finish":
                finish_job()
            else:
                install_module()
        raise SystemExit(0)
    try:
        main()
    except (ValueError,TypeError,AttributeError,OSError,subprocess.SubprocessError) as exc:
        error = str(exc) if type(exc) is ValueError else "Не удалось применить настройки. Проверьте службу управления."
        print(json.dumps({"ok":False,"error":error}),flush=True)
