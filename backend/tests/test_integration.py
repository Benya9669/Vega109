import asyncio
import io
import shutil
import subprocess
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest

from vega import upgrade, integration
from vega.app import VegaApp
from vega.player import PlaybackEngine


def test_buffer_cap_and_volume():
    async def run():
        client = SimpleNamespace(cache_seconds=60, set_property=AsyncMock())
        engine = Mock()
        for _ in range(5):
            await PlaybackEngine._increase_cache(engine, client)
        assert client.cache_seconds == 120
        assert client.set_property.await_count == 2
        device = SimpleNamespace(set_volume=AsyncMock())
        await integration.command(device, {"action":"volume","value":35})
        device.set_volume.assert_awaited_once_with(volume=35)
    asyncio.run(run())


def test_idle_index():
    v = SimpleNamespace(state=SimpleNamespace(settings={"index_hours":6}),
                        config=SimpleNamespace(enabled=lambda name: True),
                        player=SimpleNamespace(playing=False), _index_task=None,
                        inputs=SimpleNamespace(kind=""), _bt_streaming=False,
                        index_due={}, index_library=Mock(), smb=None, webdav=SimpleNamespace(configured=True),
                        usb=SimpleNamespace(configured=False, snapshot=lambda: {'mounted':False}),
                        nextcloud=SimpleNamespace(configured=True))
    VegaApp._scheduled_index(v, 0)
    v.player.playing=True
    VegaApp._scheduled_index(v, 100)
    v.index_library.assert_not_called()
    v.player.playing=False
    VegaApp._scheduled_index(v, 101)
    v.index_library.assert_called_once_with("nextcloud")
    v.index_due["nextcloud"] = 1000
    VegaApp._scheduled_index(v, 102)
    v.index_library.assert_called_with("webdav")
    v.config.enabled = lambda name: name != "webdav"
    v.index_library.reset_mock()
    VegaApp._scheduled_index(v, 103)
    v.index_library.assert_not_called()


def test_trial_consumed_once(tmp_path):
    for pointer, name in (("current", "slot-old"), ("trial", "slot-new")):
        (tmp_path/name).mkdir()
        (tmp_path/name/"version").write_text("0.9.0")
        (tmp_path/pointer).write_text(name)
    assert upgrade.select(tmp_path).name == "slot-new"
    assert upgrade.select(tmp_path).name == "slot-old"


def test_failed_health_restarts_previous_version(tmp_path, monkeypatch):
    monkeypatch.setattr(upgrade, "__version__", "1.0.0")
    state = tmp_path / "state"
    state.mkdir()
    (state / "queue.json").write_text("[]")
    slots = state / "releases"
    archive = tmp_path / "test.tgz"
    with tarfile.open(archive, "w:gz") as t:
        for name in ({"frontend/" + f for f in upgrade.WEB} | {"packaging/app-abi",
                     "backend/vega/__init__.py", "backend/vega/__main__.py", "backend/vega/web.py"}):
            body = {"packaging/app-abi":b"1\n", "backend/vega/__init__.py":b'__version__ = "1.1.0"'}.get(name,b"")
            item = tarfile.TarInfo("vega-1.1.0/" + name)
            item.size = len(body)
            t.addfile(item, io.BytesIO(body))
    actions = []
    def service(action):
        actions.append(action)
        if action == "start":
            assert upgrade.select(slots).is_dir()
        if action == "restart":
            assert upgrade.select(slots) is None
    for name,value in dict(STATE=state,SLOTS=slots,ARCHIVE=archive,service=service,
                           provisioned=lambda: True, healthy=lambda version: False,
                           check_signature=Mock()).items():
        monkeypatch.setattr(upgrade, name, value)
    with pytest.raises(RuntimeError, match="Trial"):
        upgrade.apply()
    assert actions == ["stop", "start", "restart"]
    assert next(slots.glob("slot-*/backup/queue.json")).read_text() == "[]"


def test_reject_bad_update_paths(tmp_path):
    payload = tmp_path / "test.tgz"
    with tarfile.open(payload,"w:gz") as t:
        entry=tarfile.TarInfo("vega-0.9.0/backend/vega/../../x.py")
        t.addfile(entry,io.BytesIO())
    with pytest.raises(ValueError,match="path"):
        upgrade.extract(payload,tmp_path,"0.8.0")
    with pytest.raises(ValueError,match="old"):
        upgrade.extract(payload,tmp_path,"0.9.0")
    assert upgrade.version("1.0.0-rc1") < upgrade.version("1.0.0")


@pytest.mark.skipif(not shutil.which("openssl"), reason="requires OpenSSL")
def test_signature_and_tamper(tmp_path):
    data, sig, private, public = [tmp_path/name for name in ("data","sig","private","public")]
    data.write_bytes(b"test")
    subprocess.run(["openssl","genpkey","-algorithm","ED25519","-out",private],check=True)
    subprocess.run(["openssl","pkey","-in",private,"-pubout","-out",public],check=True)
    subprocess.run(["openssl","pkeyutl","-sign","-rawin","-inkey",private,
                    "-in",data,"-out",sig],check=True)
    upgrade.check_signature(data, public, sig)
    data.write_bytes(b"changed")
    with pytest.raises(subprocess.CalledProcessError):
        upgrade.check_signature(data, public, sig)
