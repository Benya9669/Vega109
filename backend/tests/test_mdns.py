from pathlib import Path
import runpy
import subprocess

import pytest

helper = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/vega-mdns"))
configure = helper["configure"]


@pytest.mark.parametrize("text", [
    "[server]\nuse-ipv6=yes\n",
    "[publish]",
    "[publish]\n#publish-a-on-ipv6=no\n[reflector]\nenable-reflector=no\n",
    "[publish]\n publish-a-on-ipv6 = no\n",
])
def test_mdns_configure(text):
    result = configure(text)
    assert "[publish]\npublish-a-on-ipv6=yes\n" in result
    assert configure(result) == result
    if "[reflector]" in text:
        assert result.endswith("#publish-a-on-ipv6=no\n[reflector]\nenable-reflector=no\n")


def test_installer_respects_existing_preference():
    text = "[publish]\npublish-a-on-ipv6=no\n"
    assert configure(text, only_if_unset=True) == text


@pytest.mark.parametrize("offline", [True, False])
def test_backup_and_rollback(tmp_path, monkeypatch, offline):
    path = tmp_path / "avahi-daemon.conf"
    original = "[publish]\n# keep this line\n"
    path.write_bytes(original.encode())
    calls = []

    def restart(command, check):
        assert command == ["systemctl", "restart", "avahi-daemon.service"] and check
        calls.append(path.read_text())
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", restart)
    updated = configure(original)
    if offline:
        helper["apply"](path, updated, True)
        assert not calls and path.read_text() == updated
    else:
        with pytest.raises(subprocess.CalledProcessError):
            helper["apply"](path, updated, False)
        assert calls == [updated, original]
        assert path.read_text() == original
    assert next(tmp_path.glob("avahi-daemon.conf.vega-*")).read_text() == original
