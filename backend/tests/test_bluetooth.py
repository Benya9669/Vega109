from __future__ import annotations

from types import SimpleNamespace

from vega.bluetooth import BluetoothService, parse_managed_objects


def test_bluez_object_parsing_connected_idle_and_streaming():
    objects = {
        "/org/bluez/hci0": {
            "org.bluez.Adapter1": {
                "Address": "AA:BB:CC:DD:EE:FF",
                "Name": "VEGA-109 BT",
                "Powered": True,
                "Discoverable": False,
                "Pairable": False,
            }
        },
        "/org/bluez/hci0/dev_11_22_33_44_55_66": {
            "org.bluez.Device1": {
                "Address": "11:22:33:44:55:66",
                "Alias": "Galaxy S23",
                "Paired": True,
                "Trusted": True,
                "RSSI": -71,
                "Connected": True,
            },
            "org.bluez.MediaPlayer1": {
                "Status": "playing",
                "Position": 65000,
                "Track": {
                    "Title": "Track",
                    "Artist": "Artist",
                    "Album": "Album",
                    "Duration": 245000,
                },
            },
            "org.bluez.MediaTransport1": {
                "State": "active",
                "Device": "/org/bluez/hci0/dev_11_22_33_44_55_66",
                "Codec": 2,
            },
        },
    }
    parsed = parse_managed_objects(objects)
    assert parsed["adapters"][0]["alias"] == ""
    assert parsed["devices"][0]["name"] == "Galaxy S23"
    assert parsed["devices"][0]["connected"] is True
    assert parsed["player"]["status"] == "playing"
    assert parsed["player"]["position"] == 65000
    assert parsed["player"]["track"]["duration"] == 245
    assert parsed["transport_active"] is True

    idle = {
        "/org/bluez/hci0/dev_11_22_33_44_55_66": {
            "org.bluez.Device1": {
                "Address": "11:22:33:44:55:66",
                "Alias": "Galaxy S23",
                "Paired": True,
                "Connected": True,
            }
        }
    }
    assert parse_managed_objects(objects)["devices"][0]["rssi"] == -71
    parsed_idle = parse_managed_objects(idle)
    assert parsed_idle["devices"][0]["connected"] is True
    assert parsed_idle["player"] is None
    assert parsed_idle["transport_active"] is False


def test_avrcp_progress_repeats_pause_seek_track_and_disconnect(monkeypatch):
    now = 100.0
    monkeypatch.setattr("vega.bluetooth.time", SimpleNamespace(monotonic=lambda: now))
    service = BluetoothService(SimpleNamespace(settings={}))

    def report(position, status="playing", title="First"):
        data = {"Status": status, "Position": position, "Track": {"Title": title, "Duration": 98500}}
        parsed = parse_managed_objects({"/phone/player0": {"org.bluez.MediaPlayer1": data}})
        service._update_player(parsed["media_path"], parsed["player"])

    def position():
        return service.snapshot()["avrcp"]["position"]

    report(65000)
    assert position() == 65000
    now += 2
    report(65000)
    assert position() == 67000
    assert service.player["position"] == 65000
    report(12500)
    assert position() == 12500
    report(13000, "paused")
    now += 30
    assert position() == 13000
    report(13000)
    now += 90
    assert position() == 98500
    report(13000, title="Second")
    assert position() == 13000
    report(0)
    assert position() == 0
    service._update_player("", None)
    assert position() is None


def test_avrcp_missing_and_invalid_time_values():
    for unknown in (None, -1, 0xFFFFFFFF, "unknown"):
        media = {"Track": {"Duration": unknown}}
        if unknown is not None:
            media["Position"] = unknown
        parsed = parse_managed_objects({"/player": {"org.bluez.MediaPlayer1": media}})
        assert parsed["player"]["position"] is None
        assert parsed["player"]["track"]["duration"] == 0
