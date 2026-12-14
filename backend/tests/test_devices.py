from __future__ import annotations

from vega.devices import live_mode_label, parse_pw_dump, select_dac


def _device(props: dict, obj_id: int = 10) -> dict:
    return {
        "id": obj_id,
        "type": "PipeWire:Interface:Device",
        "info": {"props": props},
    }


def _node(props: dict, obj_id: int = 20, state: str = "idle") -> dict:
    return {
        "id": obj_id,
        "type": "PipeWire:Interface:Node",
        "info": {"state": state, "props": props},
    }


def _dac(
    *,
    node_id: int,
    path: str,
    serial: str = "",
    name: str = "USB Audio Device",
    vendor: str = "0d8c",
    product: str = "0014",
    card: str = "2",
) -> tuple[dict, dict]:
    device = _device(
        {
            "device.api": "alsa",
            "device.bus": "usb",
            "device.bus_path": path,
            "device.vendor.id": vendor,
            "device.product.id": product,
            "device.serial": serial,
            "alsa.card_name": name,
            "alsa.driver_name": "snd_usb_audio",
            "api.alsa.card": card,
        },
        obj_id=node_id - 1,
    )
    node = _node(
        {
            "media.class": "Audio/Sink",
            "node.name": f"alsa_output.usb-{name.replace(' ', '_')}-{node_id}.analog-stereo",
            "node.description": name,
            "node.virtual": False,
            "device.id": node_id - 1,
            "device.api": "alsa",
            "device.bus": "usb",
            "device.bus_path": path,
            "device.serial": serial,
            "device.vendor.id": vendor,
            "device.product.id": product,
            "alsa.driver_name": "snd_usb_audio",
            "alsa.card_name": name,
            "api.alsa.card": card,
            "priority.session": 1000,
            "audio.channels": 2,
        },
        obj_id=node_id,
    )
    return device, node


def test_device_audio_format_and_rate_are_exposed():
    d1, n1 = _dac(node_id=40, path="pci-usb-0:1.2:1.0")
    d1["info"]["params"] = {
        "Props": [
            {"params": ["audio.channels", 2, "audio.format", "S24_3LE", "audio.rate", 96000]}
        ]
    }
    dac = parse_pw_dump([d1, n1])[0]
    assert dac.device_id == 39
    assert dac.actual_format == "S24_3LE"
    assert dac.actual_rate == 96000
    assert dac.live_mode == ("", 0, "")
    assert dac.to_json()["actual_rate"] == 0


def test_playback_format_prefers_live_pcm_and_clears_on_suspend(tmp_path):
    device, node = _dac(node_id=40, path="pci-usb-0:1.2:1.0", card="2")
    node["info"]["state"] = "running"
    node["info"]["props"].update({"alsa.device": 1, "alsa.subdevice": 0})
    node["info"]["params"] = {"Format": [{"format": "S32LE", "rate": 48000}]}
    for pcm in ("pcm0p", "pcm1c", "pcm1p"):
        params = tmp_path / "card2" / pcm / "sub0" / "hw_params"
        params.parent.mkdir(parents=True)
        params.write_text("format: S16_LE\nrate: 48000 (48000/1)\n")
    params.write_text("access: MMAP_INTERLEAVED\nformat: S24_3LE\nchannels: 2\nrate: 44100 (44100/1)\n")

    def read():
        return parse_pw_dump([device, node], asound_root=tmp_path)[0]

    dac = read()
    assert dac.live_mode == ("S24_3LE", 44100, "alsa")
    assert live_mode_label(dac) == "ЦАП · ALSA · 24 бит (S24_3LE) · 44,1 кГц"
    node["info"]["state"] = "suspended"
    assert read().live_mode == ("", 0, "")
    assert "ожидании" in live_mode_label(read())
    node["info"]["state"] = "running"
    params.write_text("closed\n")
    assert read().live_mode == ("S32LE", 48000, "pipewire")
    assert "Выход PipeWire" in live_mode_label(read())
    node["info"]["params"] = {"EnumFormat": [{"format": "S16LE", "rate": 96000}]}
    assert read().live_mode == ("", 0, "")
    assert read().uid == dac.uid


def test_ambiguous_pcm_and_invalid_device_number_are_not_guessed(tmp_path):
    device, node = _dac(node_id=40, path="pci-usb-0:1.2:1.0", card="2")
    node["info"]["state"] = "running"
    for n in (0, 1):
        params = tmp_path / "card2" / f"pcm{n}p" / "sub0" / "hw_params"
        params.parent.mkdir(parents=True)
        params.write_text("format: S16_LE\nrate: 48000\n")
    for pcm in ("", "*/../../", "3"):
        node["info"]["props"]["alsa.device"] = pcm
        assert parse_pw_dump([device, node], asound_root=tmp_path)[0].live_mode == ("", 0, "")


def test_usb_dac_discovery_filters_non_playback_outputs():
    d1, n1 = _dac(node_id=40, path="pci-0000:01:00.0-usb-0:1.2:1.0")
    d2, n2 = _dac(node_id=50, path="pci-0000:01:00.0-usb-0:1.3:1.0", name="Second DAC")
    serial_d, serial_n = _dac(
        node_id=60,
        path="pci-0000:01:00.0-usb-0:1.4:1.0",
        serial="SN-123456",
        name="Named DAC",
    )
    objects = [
        d1, n1, d2, n2, serial_d, serial_n,
        _node(
            {
                "media.class": "Audio/Sink",
                "node.name": "alsa_output.pci-0000:00:1f.3.hdmi-stereo",
                "node.description": "Built-in HDMI",
                "node.virtual": False,
                "device.api": "alsa",
                "device.bus": "pci",
                "audio.channels": 2,
            },
            obj_id=70,
        ),
        _node(
            {
                "media.class": "Audio/Sink",
                "node.name": "bluez_output.AC_12_2F_00_00_01.1",
                "node.description": "Galaxy S23",
                "device.api": "bluez5",
                "audio.channels": 2,
            },
            obj_id=80,
        ),
        _node(
            {
                "media.class": "Audio/Sink",
                "node.name": "vega_silent",
                "node.description": "Vega Silent",
                "node.virtual": True,
                "device.api": "alsa",
                "audio.channels": 2,
            },
            obj_id=90,
        ),
        _node(
            {
                "media.class": "Audio/Source",
                "node.name": "alsa_input.usb-mic",
                "node.description": "USB microphone",
                "node.virtual": False,
                "device.api": "alsa",
                "device.bus": "usb",
                "device.bus_path": "pci-0000:01:00.0-usb-0:1.5:1.0",
                "alsa.driver_name": "snd_usb_audio",
                "audio.channels": 1,
            },
            obj_id=100,
        ),
    ]
    dacs = parse_pw_dump(objects)
    assert len(dacs) == 3
    assert all("dac-" in d.uid for d in dacs)
    assert any(d.description == "Named DAC" for d in dacs)
    assert len({d.uid for d in dacs}) == 3


def test_unnamed_identical_dongles_are_distinguished_by_usb_path():
    d1, n1 = _dac(node_id=40, path="pci-0000:01:00.0-usb-0:1.2:1.0")
    d2, n2 = _dac(node_id=50, path="pci-0000:01:00.0-usb-0:1.3:1.0")
    dacs = parse_pw_dump([d1, n1, d2, n2])
    assert len(dacs) == 2
    assert dacs[0].uid != dacs[1].uid


def test_uid_survives_card_renumbering_and_node_id_change():
    d1, n1 = _dac(node_id=40, path="pci-0000:01:00.0-usb-0:1.2:1.0", card="2")
    d2, n2 = _dac(node_id=90, path="pci-0000:01:00.0-usb-0:1.2:1.0", card="5")
    first = parse_pw_dump([d1, n1])[0]
    second = parse_pw_dump([d2, n2])[0]
    assert first.uid == second.uid


def test_uid_with_serial_survives_port_change():
    d1, n1 = _dac(node_id=40, path="pci-0000:01:00.0-usb-0:1.2:1.0", serial="SN-ABC")
    d2, n2 = _dac(node_id=50, path="pci-0000:01:00.0-usb-0:1.9:1.0", serial="SN-ABC")
    assert parse_pw_dump([d1, n1])[0].uid == parse_pw_dump([d2, n2])[0].uid


def test_selection_on_cold_start_uses_last_then_stable_order():
    d1, n1 = _dac(node_id=40, path="pci-usb-0:1.2:1.0", name="A")
    d2, n2 = _dac(node_id=50, path="pci-usb-0:1.3:1.0", name="B")
    devices = parse_pw_dump([d1, n1, d2, n2])
    first, second = devices
    selected = select_dac(devices, mode="auto", preferred_uid=None, last_uid=second.uid, initial=True)
    assert selected.active is not None and selected.active.uid == second.uid
    fallback = select_dac(devices, mode="auto", preferred_uid=None, last_uid="missing", initial=True)
    assert fallback.active.uid == first.uid


def test_new_device_takes_over_in_auto_but_not_when_pinned():
    d1, n1 = _dac(node_id=40, path="pci-usb-0:1.2:1.0", name="A")
    d2, n2 = _dac(node_id=50, path="pci-usb-0:1.3:1.0", name="B")
    a = parse_pw_dump([d1, n1])[0]
    both = parse_pw_dump([d1, n1, d2, n2])
    b = next(d for d in both if d.uid != a.uid)
    selected = select_dac(
        both,
        mode="auto",
        preferred_uid=None,
        last_uid=a.uid,
        previous_uids={a.uid},
        current_uid=a.uid,
    )
    assert selected.active.uid == b.uid
    pinned = select_dac(
        both,
        mode="pinned",
        preferred_uid=a.uid,
        last_uid=b.uid,
        previous_uids={a.uid},
        current_uid=b.uid,
    )
    assert pinned.active.uid == a.uid
    assert not pinned.preferred_missing


def test_pinned_disappearance_falls_back_and_reports_it():
    d1, n1 = _dac(node_id=40, path="pci-usb-0:1.2:1.0", name="A")
    d2, n2 = _dac(node_id=50, path="pci-usb-0:1.3:1.0", name="B")
    devices = parse_pw_dump([d1, n1, d2, n2])
    first, second = devices
    selected = select_dac(
        devices,
        mode="pinned",
        preferred_uid="do-not-exist",
        last_uid=second.uid,
        current_uid=None,
    )
    assert selected.active.uid == second.uid
    assert selected.preferred_missing is True


def test_no_devices_returns_none():
    selected = select_dac([], mode="auto", preferred_uid=None, last_uid="x", initial=True)
    assert selected.active is None
    assert selected.reason == "no_dac"
