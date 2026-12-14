import os
from pathlib import Path
import runpy
import stat
import struct
import wave

import pytest

from vega import features, hifi, upgrade
from vega.app import AppConfig


def test_disabled_and_installed_are_separate(monkeypatch):
    monkeypatch.setenv("VEGA_MODULES", "core,bluetooth,ldac")
    monkeypatch.setenv("VEGA_DISABLED", "bluetooth,nextcloud")
    cfg = AppConfig.from_env()
    assert cfg.installed("bluetooth") and cfg.installed("ldac")
    assert not any(cfg.enabled(k) for k in ("bluetooth","ldac","nextcloud","smb"))
    assert cfg.enabled("radio")
    cfg.disabled = frozenset()
    assert all(cfg.enabled(k) for k in ("bluetooth","ldac","nextcloud"))
    assert not cfg.enabled("smb")


@pytest.mark.skipif(os.name != "posix", reason="Linux systemd helper")
def test_control_rejects_stale_unknown_and_rolls_back(tmp_path, monkeypatch):
    execute = runpy.run_path(str(Path(__file__).parents[2]/"packaging/control.py"))["execute"]
    env = execute.__globals__
    assert set(features.LABELS) == env["BASE"] | env["OPTIONAL"]
    flags = tmp_path/"disabled.conf"
    (tmp_path/"modules.conf").write_text("VEGA_MODULES=core,bluetooth,ldac\n")
    for key,value in (("ETC",tmp_path),("FLAGS",flags),("hardware",lambda *args:None)):
        monkeypatch.setitem(env,key,value)
    data = {"action":"modules","changes":{"radio":False,"bluetooth":False},"previous":[]}
    assert execute(data)["restart"]
    saved = flags.read_bytes()
    assert saved == b"VEGA_DISABLED=bluetooth,radio\n"
    with pytest.raises(ValueError,match="вкладке"):
        execute(data)
    data["previous"] = ["bluetooth","radio"]
    for change in ({"dlna":True},{"radio":"no"},{"ldac":True},{"tidal":True},{"../":False}):
        with pytest.raises(ValueError):
            execute({**data,"changes":change})
    for action in ("reboot","poweroff","command"):
        with pytest.raises(ValueError):
            execute({"action":action})
    assert flags.read_bytes()==saved
    calls=[]
    def hardware(installed, disabled, changed):
        calls.append(disabled)
        if len(calls)==1:
            raise OSError("test")
    monkeypatch.setitem(env,"hardware",hardware)
    with pytest.raises(OSError):
        execute({**data,"changes":{"bluetooth":True}})
    assert flags.read_bytes()==saved and calls == [{"radio"},{"bluetooth","radio"}]


def test_releases_require_signature_asset_and_opt_in():
    def release(tag):
        name = f"vega-{tag}.tar.gz"
        return {"tag_name":"v"+tag,"assets":[{"name":name},{"name":name+".sig"}]}
    unsigned = release("1.0.4")
    unsigned["assets"].pop()
    rows = [unsigned,dict(release("1.0.3"),draft=True),release("1.0.2-rc1"),release("1.0.1")]
    assert upgrade.select_release(rows, "1.0.0-rc18", False) == "1.0.1"
    assert upgrade.select_release(rows, "1.0.0-rc18", True) == "1.0.2-rc1"
    assert upgrade.select_release(rows, "1.0.1", False) == ""


def test_room_impulse_is_bounded_and_stereo(tmp_path, monkeypatch):
    path = tmp_path/"room.wav"
    def write(left):
        with wave.open(str(path),"wb") as file:
            file.setparams((2,2,48000,2,"NONE",""))
            file.writeframes(struct.pack("<hhhh",left,16000,left,0))
    write(16000)
    original = Path.stat
    def owned(p, *args, **kwargs):
        result = original(p,*args,**kwargs)
        if p == path:
            items=list(result)
            items[stat.ST_UID]=0
            items[stat.ST_MODE] &= ~0o022
            return os.stat_result(items)
        return result
    monkeypatch.setattr(Path,"stat",owned)
    assert hifi.room_impulse(path)==str(path)
    config=hifi.filter_config(hifi.options({"mode":"parametric"}),"dac",room=str(path))
    graph=config["context.modules"][-1]["args"]["filter.graph"]
    assert [n["config"]["channel"] for n in graph["nodes"] if n["label"]=="convolver"] == [0,1]
    write(17000)
    assert not hifi.room_impulse(path)
