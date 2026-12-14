from __future__ import annotations

from vega.auth import AuthManager, hash_password, verify_password
from vega.state import StateStore, redact


def test_broken_external_permissions_and_schedule_fail_closed(tmp_path):
    import json
    state = StateStore(tmp_path)
    state.state_path.write_text(json.dumps({"settings":{"controller":{"scope":"control","digest":42},
                                                       "index_hours":"often","volume":31}}))
    state.load()
    assert state.settings["index_hours"] == 0
    assert state.settings["controller"] == {"scope":"off","digest":""}
    assert state.settings["volume"] == 31


def test_password_hash_roundtrip():
    encoded = hash_password("s3cret", rounds=1000)
    assert verify_password("s3cret", encoded)
    assert not verify_password("wrong", encoded)


def test_sessions_are_hashed_and_expire(tmp_path):
    state = StateStore(tmp_path)
    state.load()
    auth = AuthManager(state)
    token = auth.setup("secret1")
    assert auth.validate(token)
    assert token not in state.auth["sessions"]
    auth.revoke(token)
    assert not auth.validate(token)


def test_password_change_invalidates_sessions(tmp_path):
    state = StateStore(tmp_path)
    state.load()
    auth = AuthManager(state)
    token = auth.setup("secret1")
    auth.change_password("secret1", "secret2")
    assert not auth.validate(token)
    assert auth.check_password("secret2")


def test_redaction_removes_subsonic_credentials():
    text = "GET https://cloud.example/index.php/apps/music/subsonic/rest/ping?u=alice&p=SECRET&apiKey=TOKEN&f=json"
    cleaned = redact(text)
    assert "SECRET" not in cleaned
    assert "TOKEN" not in cleaned
    assert "alice" in cleaned
