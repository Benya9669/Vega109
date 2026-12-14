"""Exercise the system updater only inside a temporary directory."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(os.name != "posix", reason="Linux OTA worker")


@pytest.fixture
def worker(tmp_path):
    env = runpy.run_path(str(ROOT / "packaging/ota.py"))["deploy"].__globals__
    env.update(BASE=tmp_path, JOB=tmp_path/"job", JOURNAL=tmp_path/"journal",
               KEY=tmp_path/"public", PORT=8123,
               pwd=SimpleNamespace(getpwnam=lambda name: SimpleNamespace(pw_uid=999)),
               user=lambda *args: None, reload_services=lambda: None)
    return env


@pytest.mark.parametrize("trial", ["ready", "failure", "interrupted"])
def test_trial(worker, tmp_path, trial):
    old, new, extra = (tmp_path/name for name in ("old","new","extra"))
    old.write_bytes(b"old")
    old.chmod(0o755)
    new.write_bytes(b"new")
    files = {old:(new,0o644), extra:(new,0o644)}
    worker["run"] = lambda *args: None
    worker["healthy"] = lambda version: trial == "ready"
    if trial == "interrupted":
        worker["backup"](files,"1.0.1")
        old.write_bytes(b"partial")
        extra.write_bytes(b"partial")
        worker["restore"](boot=True)
    elif trial == "failure":
        with pytest.raises(RuntimeError, match="readiness"):
            worker["deploy"](files,"1.0.1")
    else:
        worker["deploy"](files,"1.0.1")
    success = trial == "ready"
    assert old.read_bytes() == (b"new" if success else b"old")
    assert old.stat().st_mode & 0o777 == (0o644 if success else 0o755)
    assert extra.exists() == success
    assert not worker["JOURNAL"].exists()
    assert json.loads(worker["JOB"].read_text())["stage"] == ("installed" if success else "rollback")


@pytest.mark.parametrize("name", ["../outside","/outside","link","duplicate"])
def test_reject_unsafe_archive(worker, tmp_path, name):
    with tarfile.open(tmp_path/"payload","w:gz") as archive:
        item = tarfile.TarInfo("vega-1.0.1/"+name)
        if name == "link":
            item.type = tarfile.SYMTYPE
            item.linkname = "../outside"
        archive.addfile(item)
        if name == "duplicate":
            archive.addfile(item)
    with pytest.raises((ValueError,FileExistsError)):
        worker["unpack"](tmp_path,"1.0.1")
    assert not (tmp_path/"outside").exists()


def test_signed_release_roundtrip(worker, tmp_path):
    def openssl(*args, data=None):
        return subprocess.run(["openssl",*args],input=data,stdout=subprocess.PIPE,check=True).stdout

    key = openssl("genpkey","-algorithm","Ed25519")
    pub = worker["KEY"]
    pub.write_bytes(openssl("pkey","-pubout",data=key))
    build = runpy.run_path(str(ROOT/"scripts/release.py"))["build"]
    source = tmp_path/"source"
    for name in (ROOT/"packaging/files.txt").read_text().splitlines():
        (source/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/name,source/name)
    (source/"packaging/ota.sha256").write_text(hashlib.sha256(pub.read_bytes()).hexdigest())
    build.__globals__["ROOT"] = source
    apk = tmp_path/"vega-109-android.apk"
    apk.write_bytes(b"test")
    build(tmp_path,apk,pub)
    payload = tmp_path/"payload"
    next(tmp_path.glob("vega-*.tar.gz")).rename(payload)
    (tmp_path/"payload.sig").write_bytes(openssl(
        "pkeyutl","-sign","-inkey","/dev/stdin","-rawin","-in",str(payload),data=key))
    worker["verify"](tmp_path,pub)
    version = worker["code_version"](source/"backend/vega/__init__.py")
    root = worker["unpack"](tmp_path,version)
    files = worker["targets"](root)
    assert "VEGA_PORT=8123" in files[Path("/etc/systemd/user/vega.service")][0].read_text()
    assert "user@999.service" in files[Path("/etc/systemd/system/vega-ota-recover.service")][0].read_text()
    assert all(not str(path).startswith("/var/lib/") for path in files)
    run = worker["run"]
    calls = []
    def packages(*args, **kwargs):
        if args[0] == "bash":
            return run(*args,**kwargs)
        calls.append(args)
        return SimpleNamespace(stdout="")
    worker["run"] = packages
    worker["dependencies"](root)
    assert "--no-remove" in calls[-1] and "mpv" in calls[-1]
    worker["run"] = run
    with payload.open("ab") as out:
        out.write(b"changed")
    with pytest.raises(subprocess.CalledProcessError):
        worker["verify"](tmp_path,pub)

def test_previous_version_is_local_single_step_and_reversible_on_failure(worker,tmp_path):
    marker, new, extra = (tmp_path/name for name in ("installed","new","extra"))
    marker.write_text('__version__ = "1.0.0-rc20"')
    new.write_text('__version__ = "1.0.0-rc21"')
    worker.update(MARKER=marker,HISTORY=tmp_path/"history",healthy=lambda v: True)
    old,target = "1.0.0-rc20","1.0.0-rc21"
    worker["deploy"]({marker:(new,0o644), extra:(new,0o644)},target)
    assert "records" not in worker["HISTORY"].read_text()
    with pytest.raises(ValueError):
        worker["previous_files"]("1.0.0-rc19",target)
    files = worker["previous_files"](old,target)
    worker["healthy"] = lambda v: False
    with pytest.raises(RuntimeError):
        worker["deploy"](files,old,manual=True)
    assert worker["code_version"](marker) == target and extra.exists()
    worker["healthy"] = lambda v: True
    worker["deploy"](files,old,manual=True)
    assert worker["code_version"](marker) == old and not extra.exists()
    with pytest.raises(ValueError):
        worker["previous_files"](target,old)

def test_agent_restart_is_bounded_even_for_rc19_worker(worker,monkeypatch):
    agent = ROOT/"packaging/systemd/vega-bt-agent.service"
    assert "TimeoutStopSec=5s" in agent.read_text().splitlines()
    calls = []
    worker["run"] = lambda *args: calls.append(args)
    monkeypatch.setattr(Path,"is_file",lambda path: True)
    worker["reload_services"] = runpy.run_path(str(ROOT/"packaging/ota.py"))["reload_services"]
    worker["reload_services"].__globals__.update(run=worker["run"],user=worker["user"])
    worker["reload_services"]()
    assert ("systemctl","--no-block","try-restart",agent.name) in calls
