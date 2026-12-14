"""Root side of the Vega settings socket. No client-supplied paths or commands."""
import fcntl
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
BASE = {"nextcloud","usb","webdav","radio","podcast","spotify","convolution"}
OPTIONAL = {"bluetooth","smb","airplay","dlna","ldac","mdns","panel","mqtt","oled"}


def names(path: Path, field: str) -> set[str]:
    if not path.exists():
        return set()
    value = path.read_text().strip()
    if not re.fullmatch(field + "=[a-z,]*", value):
        raise ValueError("Повреждён список модулей")
    return set(filter(None, value.partition("=")[2].split(",")))


def store(disabled: set[str]) -> None:
    with tempfile.NamedTemporaryFile(mode="w",dir=ETC,delete=False) as file:
        file.write("VEGA_DISABLED=" + ",".join(sorted(disabled)) + "\n")
        file.flush()
        os.fsync(file.fileno())
    os.chmod(file.name, 0o644)
    os.replace(file.name, FLAGS)


def command(*args, data=None) -> None:
    subprocess.run(args, input=data, timeout=12, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})


def user(*args) -> None:
    run = "/run/user/" + str(pwd.getpwnam("vega").pw_uid)
    command("runuser","-u","vega","--","env","XDG_RUNTIME_DIR="+run,
            "DBUS_SESSION_BUS_ADDRESS=unix:path="+run+"/bus","systemctl","--user",*args)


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


def execute(request: dict) -> dict:
    if not isinstance(request, dict):
        raise ValueError("Ожидается команда Vega")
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
    with open("/run/vega-control.lock","w") as lock:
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
    try:
        main()
    except (ValueError,TypeError,AttributeError,OSError,subprocess.SubprocessError) as exc:
        error = str(exc) if type(exc) is ValueError else "Не удалось применить настройки. Проверьте службу управления."
        print(json.dumps({"ok":False,"error":error}),flush=True)
