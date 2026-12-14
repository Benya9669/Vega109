from __future__ import annotations

import json

from vega.audio import EQ_FREQS, PipeWireAudio, _parse_active_bluetooth_codec


def test_ladspa_control_values_have_gains_and_fixed_frequencies():
    gains = [1, 2, 3, 4, 5, 6, 7, 8]
    control = PipeWireAudio._eq_control_string(gains)
    values = control.split(",")
    assert len(values) == 16
    assert [float(v) for v in values[:8]] == gains
    assert [int(v) for v in values[8:]] == EQ_FREQS


def test_runtime_equalizer_props_json():
    payload = json.loads(PipeWireAudio.eq_params_json([-1.0] * 8))
    params = payload["params"]
    assert params[0] == "Band 1 Gain [dB]"
    assert params[1] == -1.0
    assert params[-2] == "Band 8 Gain [dB]"
    assert params[-1] == -1.0


def _bluetooth_node(codec, state="running", profile="a2dp-source"):
    return {
        "type": "PipeWire:Interface:Node",
        "id": 8,
        "info": {
            "state": state,
            "props": {
                "media.class": "Stream/Output/Audio",
                "api.bluez5.profile": profile,
                "api.bluez5.codec": codec,
            },
        },
    }


def test_codec_only_reports_a_running_incoming_a2dp_node():
    aptx_hd = _bluetooth_node("aptx_hd")
    suspended = _bluetooth_node("sbc", state="suspended")
    outgoing = _bluetooth_node("aptx", profile="a2dp-sink")
    assert _parse_active_bluetooth_codec([suspended, outgoing, aptx_hd]) == "aptx_hd"
    assert _parse_active_bluetooth_codec([_bluetooth_node("ldac")]) == "ldac"
    assert _parse_active_bluetooth_codec([suspended, outgoing]) is None
    assert _parse_active_bluetooth_codec([aptx_hd, _bluetooth_node("sbc")]) is None
    assert _parse_active_bluetooth_codec([aptx_hd, _bluetooth_node(None)]) is None


def test_pw_dump_is_reused_between_queries(tmp_path):
    import asyncio

    payload = [
        {
            "type": "PipeWire:Interface:Node",
            "id": 7,
            "info": {
                "props": {
                    "media.class": "Audio/Sink",
                    "node.name": "usb-dac",
                    "device.api": "alsa",
                }
            },
        },
        _bluetooth_node("aptx_hd"),
    ]

    class Runner:
        def __init__(self):
            self.calls = 0

        async def run(self, argv, timeout=15):
            self.calls += 1
            return 0, json.dumps(payload), ""

    runner = Runner()
    audio = PipeWireAudio(object(), tmp_path, runner=runner)
    asyncio.run(audio.list_dacs())
    assert audio.bluetooth_codec == "aptx_hd"
    assert asyncio.run(audio.list_bluez_nodes()) == [8]
    assert asyncio.run(audio.bluetooth_graph_active())
    assert runner.calls == 1

    payload.pop()
    asyncio.run(audio.list_dacs())
    assert audio.bluetooth_codec is None
    assert not asyncio.run(audio.bluetooth_graph_active())


def test_mute_only_targets_incoming_bluetooth_audio():
    from vega.audio import _parse_bluez_nodes

    incoming = _bluetooth_node("ldac")
    incoming["info"]["props"]["object.serial"] = 620
    outgoing = _bluetooth_node("sbc", profile="a2dp-sink")
    outgoing["id"] = 9
    outgoing["info"]["props"]["device.api"] = "bluez5"

    def node(i, name, kind):
        return {"id": i, "type": "PipeWire:Interface:Node",
                "info": {"props": {"node.name": name, "media.class": kind}}}

    graph = [
        incoming, outgoing, node(10, "mpv", "Stream/Output/Audio"),
        node(11, "bluez_input.phone", "Audio/Source"),
        node(12, "bluez_output.headphones", "Audio/Sink"),
        node(13, "alsa_output.usb", "Audio/Sink"), node(0, "bluez_input.invalid", "Audio/Source"),
    ]
    assert _parse_bluez_nodes(graph) == {8: ("620", "running"), 11: ("", "")}
