import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_both_remote_clients_cover_web_api():
    import re
    native = "\n".join(f.read_text("utf8") for f in (ROOT/"android/src").rglob("*.java"))
    paths = set(re.findall("/api/[a-zA-Z/0-9_-]+", (ROOT/"frontend/app.js").read_text("utf8")))
    assert not {p for p in paths if p not in native}
    assert "android.webkit.WebView" not in native


def test_native_remote_resources_in_distribution():
    from xml.etree import ElementTree
    manifest = set((ROOT / "packaging/files.txt").read_text("utf8").splitlines())
    native_files = list((ROOT / "android/src").rglob("*.java"))
    drawables = list((ROOT / "android/res/drawable").glob("*.xml"))
    assert not {p.relative_to(ROOT).as_posix() for p in native_files + drawables} - manifest
    # The native build resolves these by name at runtime, outside javac's checks.
    names = {p.stem for p in drawables}
    for icon in ("play", "pause", "stop", "prev", "next", "volume", "mute", "repeat",
                 "repeat_one", "shuffle", "cloud", "folder", "usb", "bt", "speaker",
                 "settings", "up", "down", "trash", "search", "refresh", "expand"):
        assert "vega_" + icon in names
    for resource in drawables:
        root = ElementTree.parse(resource).getroot()
        assert root.tag == "vector" and root.find("path") is not None


def test_android_remote_controls_packaged():
    from xml.etree import ElementTree

    android = "{http://schemas.android.com/apk/res/android}"
    manifest = ElementTree.parse(ROOT / "android/AndroidManifest.xml")
    files = set((ROOT / "packaging/files.txt").read_text("utf8").splitlines())
    assert manifest.getroot().get("package") == "ru.vega109.app"
    assert manifest.find(f".//receiver[@{android}name='eu.vega109.app.AppUpdate$Result']").get(android+"exported") == "false"
    tile = manifest.find(f".//service[@{android}name='eu.vega109.app.RemoteTile']")
    assert tile.get(android+"permission") == "android.permission.BIND_QUICK_SETTINGS_TILE"
    assert manifest.find(f".//activity[@{android}name='eu.vega109.app.ControlsTest']") is None
    for height, layout, suffix in ((1, "widget", ""), (2, "widget_large", "$Expanded")):
        receiver = manifest.find(f".//receiver[@{android}name='eu.vega109.app.RemoteWidget{suffix}']")
        assert receiver.get(android+"exported") == "false"
        assert receiver.find("meta-data").get(android+"resource") == "@xml/"+layout+"_info"
        info = f"android/res/xml/{layout}_info.xml"
        view = f"android/res/layout/{layout}.xml"
        assert {info, view} <= files
        provider = ElementTree.parse(ROOT / info).getroot()
        assert provider.get(android+"targetCellWidth") == "4"
        assert provider.get(android+"targetCellHeight") == str(height)
        assert provider.get(android+"initialLayout") == "@layout/"+layout
        ids = {e.get(android+"id") for e in ElementTree.parse(ROOT / view).iter()}
        assert {"@+id/song", "@+id/previous", "@+id/toggle", "@+id/next"} <= ids
        if height == 2:
            assert {"@+id/mute", "@+id/quieter", "@+id/louder", "@+id/input_name"} <= ids


def test_shared_mobile_fonts(tmp_path):
    import runpy
    import tarfile

    css = (ROOT / "frontend/styles.css").read_text("utf8")
    worker = (ROOT / "frontend/sw.js").read_text("utf8")
    activity = (ROOT / "android/src/eu/vega109/app/MainActivity.java").read_text("utf8")
    assert '-A "$ROOT/../frontend/fonts"' in (ROOT / "android/build.sh").read_text("utf8")
    apk = tmp_path / "test.apk"
    apk.write_bytes(b"test")
    runpy.run_path(str(ROOT / "scripts/release.py"))["build"](tmp_path, apk)
    with tarfile.open(next(tmp_path.glob("*.tar.gz"))) as bundle:
        for name in ("arimo-400.ttf", "arimo-700.ttf", "gelasio-700.ttf"):
            assert name in activity
            assert "/fonts/" + name in css and "/fonts/" + name in worker
            file = ROOT / "frontend/fonts" / name
            assert file.read_bytes().startswith(b"\x00\x01\x00\x00")
            member = next(m for m in bundle if m.name.endswith("/frontend/fonts/" + name))
            assert bundle.extractfile(member).read() == file.read_bytes()
        for family in ("arimo", "gelasio"):
            assert any(m.name.endswith(f"/fonts/{family}-OFL.txt") for m in bundle)


def test_native_transport_and_navigation_icons_match_web():
    import re
    from xml.etree import ElementTree

    html = (ROOT / "frontend/index.html").read_text("utf8")
    symbols = [ElementTree.fromstring(s) for s in re.findall(r"<symbol\b.*?</symbol>", html, re.S)]
    paths = {s.attrib["id"]: [p.attrib["d"] for p in s.findall("path")] for s in symbols}
    for icon in ("play", "pause", "prev", "next", "volume", "mute", "repeat", "repeat_one", "shuffle",
                 "bt", "usb", "library", "settings", "queue", "eq", "hifi", "lock", "link", "diagnostic", "display",
                 "radio", "clock", "chevron", "inputs", "more"):
        vector = ElementTree.parse(ROOT / "android/res/drawable" / f"vega_{icon}.xml")
        data = [p.attrib["{http://schemas.android.com/apk/res/android}pathData"] for p in vector.findall("path")]
        assert data == paths["i-" + icon.replace("_", "-")], icon


@pytest.mark.skipif(not shutil.which("javac") or not shutil.which("java"), reason="requires JDK")
@pytest.mark.parametrize("name", ["DiscoveryAddress", "SharedUrl", "ReleaseVersion"])
def test_native_helpers(tmp_path, name):
    subprocess.run(["javac", "--release", "11", "-encoding", "UTF-8", "-d", str(tmp_path),
                    f"android/src/eu/vega109/app/{name}.java",
                    f"android/tests/{name}Test.java"], cwd=ROOT, check=True)
    subprocess.run(["java", "-ea", "-cp", str(tmp_path), f"eu.vega109.app.{name}Test"],
                   check=True)


@pytest.fixture
def native_bash():
    bash = shutil.which("bash")
    if not bash or (sys.platform == "win32" and Path(bash).parent.name.lower() == "system32"):
        pytest.skip("requires native Bash or Git Bash")
    return bash


def test_deb_covers_installer_packages(native_bash):
    import re
    bundle = (ROOT / "scripts/bundle.py").read_text("utf8")
    assert "export VEGA_SKIP_APT=1" not in bundle

    def packages(field):
        line = re.search(rf"^{field}: (.+)$", bundle, re.MULTILINE).group(1)
        return {part.split()[0] for part in line.split(",")}

    def plan(selection):
        result = subprocess.run([native_bash, "-ec", """
            source packaging/install-modules.sh
            normalize_modules "$1"
            plan_modules
            echo "${packages[*]}"
        """, "plan", selection], cwd=ROOT, capture_output=True, text=True, check=True)
        return set(result.stdout.split())

    core, full = plan("core"), plan("all")
    assert core and core <= packages("Depends")
    assert full - core == packages("Suggests")
    assert not (full - core) & packages("Depends")


def test_installer_module_selection(native_bash, tmp_path):
    def check(arg):
        return subprocess.run([native_bash, "install.sh", "--check", "--offline", "--modules=" + arg],
                              cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=10)

    minimal = check("core")
    assert minimal.returncode == 0 and "pipewire " in minimal.stdout
    assert all(p not in minimal.stdout for p in ("bluez", "cifs-utils", "avahi-daemon", "shairport-sync"))
    selected = check("oled,bluetooth,bluetooth")
    assert selected.returncode == 0 and "core,bluetooth,oled" in selected.stdout
    assert "bluez-obexd" in selected.stdout and " acl" in selected.stdout and "cifs-utils" not in selected.stdout
    assert "core,bluetooth,smb,mdns,oled" in check("default").stdout
    assert "avahi-daemon" in check("airplay").stdout
    ldac = check("ldac")
    assert ldac.returncode == 0 and "core,bluetooth,ldac" in ldac.stdout
    assert "binutils" in ldac.stdout and "bluez-obexd" in ldac.stdout
    for bad in ("", "smb,,mqtt", "bluetooth,", "typo", "core;exit", "all,smb"):
        assert check(bad).returncode == 2

    config = tmp_path / "modules.conf"
    def saved():
        return subprocess.run([native_bash, "-ec", """
            source packaging/install-modules.sh
            module_file=$1
            module_request=
            warn() { echo "$1" >&2; }
            read_modules
            plan_modules
            echo "$modules ${vega_units[*]} ${system_units[*]}"
        """, "test", config.as_posix()], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    config.write_text("VEGA_MODULES=core,smb\n", encoding="utf8")
    assert saved().stdout.strip() == "core,smb vega-smb-mount.service vega-smb-mount.path"
    config.write_text("VEGA_MODULES=core\nexit 42\n", encoding="utf8")
    assert saved().returncode == 2


def test_installer_progress(native_bash):
    def run_check(*args):
        return subprocess.run([native_bash, *args], cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", env={**os.environ, "VEGA_BT_NAME": "test-alias"})

    check = run_check("./install.sh", "--check", "--offline")
    assert check.returncode == 0 and "Версия пакета" in check.stdout and "Изменений нет" in check.stdout
    assert "test-alias" not in check.stdout + check.stderr and "\x1b" not in check.stdout
    failed = run_check("-c", "ss() { return 19; }; source ./install.sh --check")
    assert failed.returncode == 19
    assert "Проверяем комплект Vega" in failed.stderr and "код 19" in failed.stderr


@pytest.mark.parametrize("airplay,rtkit,expected", [
    ("active", True, "работает отдельно"),
    ("enabled", False, "включён отдельный автозапуск"),
    ("disabled", True, "приёмник может запускать Vega"),
])
def test_audio_service_status(native_bash, airplay, rtkit, expected):
    mocks = """
        id() { case "$*" in "-u vega") echo 987 ;; *) echo 0 ;; esac; }
        runuser() {
            case "$*" in
                *"busctl "*MaxRealtimePriority)
                    [[ "$*" == "-u vega "* && "$RTKIT" == yes ]] || return 1
                    echo "i 20" ;;
            esac
        }
        systemctl() {
            case "$*" in
                "is-active --quiet shairport-sync.service") [[ "$AIRPLAY" == active ]] ;;
                "is-enabled shairport-sync.service") echo "$AIRPLAY" ;;
                *) return 1 ;;
            esac
        }
        function shairport-sync { :; }
        ps() { :; }
        journalctl() { :; }
        curl() { :; }
        hostname() { echo localhost; }
        source scripts/vega-status
    """
    result = subprocess.run([native_bash, "-c", mocks], cwd=ROOT, check=True,
                            capture_output=True, text=True, encoding="utf-8",
                            env={**os.environ, "AIRPLAY": airplay, "RTKIT": "yes" if rtkit else "no"})
    assert expected in result.stdout
    assert ("Максимальный приоритет: 20" if rtkit else "RTKit недоступен") in result.stdout


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("ss"), reason="Linux installer")
def test_install_check_has_no_side_effects():
    script = ["bash",str(ROOT/"install.sh"),"--check"]
    subprocess.run(script + ["--offline"],check=True)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        listener.listen()
        result = subprocess.run(script,env={**os.environ,"VEGA_PORT":str(listener.getsockname()[1])},
                                capture_output=True,text=True)
        assert result.returncode == 1 and "занят" in result.stderr
        port = listener.getsockname()[1]

    if shutil.which("script"):
        def menu(keys):
            return subprocess.run(
                ["script", "-qec", "stty rows 24 cols 80; bash ./install.sh --check --tui", "/dev/null"],
                cwd=ROOT, timeout=8, input=keys, capture_output=True, text=True,
                env={**os.environ, "VEGA_PORT": str(port), "TERM": "xterm", "NO_COLOR": "1"})
        checked = menu("01\x1b[B 6\n\n")
        assert checked.returncode == 0 and "Проверка выбора" in checked.stdout
        assert "core,bluetooth,smb,oled" in checked.stdout and "Изменений нет" in checked.stdout
        assert "core,bluetooth,ldac" in menu("09\n\n").stdout
        assert "binutils" not in menu("091\n\n").stdout
        cancelled = menu("0\nq")
        assert cancelled.returncode == 130 and "Пакеты APT" not in cancelled.stdout
        assert "\x1b[?25h" in cancelled.stdout


def test_soak_summary_only_pairs_matching_processes():
    import runpy
    summary = runpy.run_path(str(ROOT/"scripts/vega-soak"))["summary"]
    rows = [{"at":at, "uptime":up, "disk_free":12345, "ready":up>0,
             "processes":{"14":{"name":"vega","start":start,"rss_kib":128,"cpu_seconds":cpu}}}
            for at,up,start,cpu in [(100,10,1,1),(110,20,1,3),(120,30,2,11),(130,0,3,0)]]
    result = summary(rows)
    assert result["reboots"] == 1 and result["not_ready"] == 1
    assert result["max_cpu_percent"]["vega"] == 20.0


def test_encoder_complete_cycle_and_contact_bounce():
    import runpy
    encoder = runpy.run_path(str(ROOT/"packaging/panel.py"))["Encoder"](0)
    assert [encoder.turn(pin,high) for pin,high in (
        (1,True),(1,False),(1,True),(2,True),(1,False),(2,False))] == [0,0,0,0,0,1]
    assert sum(encoder.turn(pin,high) for pin,high in (
        (2,True),(1,True),(2,False),(1,False))) == -1


def test_add_module_plans_are_fixed(native_bash):
    for key, expected in {
        "bluetooth":"bluez", "smb":"cifs-utils", "airplay":"shairport-sync", "dlna":"gmediarender",
        "mdns":"avahi-daemon", "ldac":"binutils", "mqtt":"python3-paho-mqtt", "panel":"python3-libgpiod",
        "oled":"acl", "spotify":"librespot",
    }.items():
        result = subprocess.run([native_bash, "packaging/add-module.sh","plan",key],cwd=ROOT,
                                text=True,capture_output=True,check=True)
        assert expected in result.stdout.splitlines()
        assert "mpv" not in result.stdout
    for key in ["all","core","mqtt,dlna","--help","qobuz","../",""]:
        result = subprocess.run([native_bash,"packaging/add-module.sh","plan",key],cwd=ROOT)
        assert result.returncode == 2
