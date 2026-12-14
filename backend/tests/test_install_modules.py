import asyncio
from unittest.mock import AsyncMock

import pytest

from vega.app import ApiError, AppConfig, VegaApp


def test_minimal_install_does_not_use_previously_enabled_modules(monkeypatch, tmp_path):
    monkeypatch.setenv("VEGA_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("VEGA_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("VEGA_MODULES", raising=False)
    assert AppConfig.from_env().enabled("bluetooth")
    monkeypatch.setenv("VEGA_MODULES", "core")
    monkeypatch.setattr("vega.inputs.shutil.which", lambda name: name)
    monkeypatch.setattr("vega.oled.Display.configured", lambda *_: pytest.fail("unexpected display"))
    (tmp_path / "state.json").write_text(
        '{"settings":{"source_mode":"bluetooth","smb":{"url":"//nas/music"}}}', encoding="utf8")

    async def run():
        app = VegaApp(AppConfig.from_env())
        assert app.inputs.available["radio"]
        assert not app.inputs.available["airplay"] and not app.inputs.available["dlna"]
        assert app.arbiter.mode == "auto" and app.state.settings["source_mode"] == "bluetooth"
        assert not app.bluetooth_snapshot()["enabled"]
        assert not app.smb.configured and app.smb.status()["state"] == "disabled"
        assert app.smb.snapshot()["url"] == "//nas/music"
        app.bluetooth.start = AsyncMock()
        app.smb.start = AsyncMock()
        app.audio.start = AsyncMock()
        app.player.start = AsyncMock()
        app._source_tick = AsyncMock()
        await app.start_services()
        try:
            assert app.ready
            await app._source_tick_locked(force=True)
            assert app.arbiter.mode == "auto" and app.state.settings["source_mode"] == "bluetooth"
            assert not app.snapshot()["modules"]["smb"]
            with pytest.raises(ApiError, match="SMB"):
                app.index_library("smb")
            app.state.settings["source_levels"] = {"smb": 31}
            await app.set_hifi({"action": "levels", "levels": {"radio": 75}})
            assert app.state.settings["source_levels"]["smb"] == 31
            app.bluetooth.start.assert_not_awaited()
            app.smb.start.assert_not_awaited()
            with pytest.raises(ApiError, match="Bluetooth"):
                await app.set_source_mode("bluetooth")
            with pytest.raises(ApiError, match="Bluetooth"):
                await app.bluetooth_start_pairing()
            with pytest.raises(ApiError, match="SMB"):
                await app.clear_smb()
            assert app.smb.snapshot()["url"] == "//nas/music"
            assert not app.smb.request_path.exists()
        finally:
            await app.stop()

    asyncio.run(run())
