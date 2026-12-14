from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import struct
import time
import wave
from pathlib import Path
from typing import Awaitable, Callable, Optional

from .devices import parse_device_audio_state, parse_pw_dump
from .model import UsbDac
from .fade import OutputFade
from . import hifi
from .state import redact

log = logging.getLogger("vega.audio")

SILENT_SINK = "vega_silent"
EQ_SINK = "vega_eq"
EQ_APP_NAME = "VegaEqualizer"
EQ_PLUGIN = "tap_eq"
EQ_LABEL = "tap_equalizer"
EQ_FREQS = [63, 160, 400, 1000, 2500, 6300, 12000, 16000]
EQ_GAIN_MIN = -12.0
EQ_GAIN_MAX = 12.0

# PipeWire device.props format names ↔ PulseAudio module format names.
FORMAT_ALSA = {
    "s16le": "S16_LE",
    "s24le": "S24_3LE",
    "s24-32le": "S24_LE",
    "s32le": "S32_LE",
    "float32le": "F32_LE",
}
ALSA_FORMAT = {value: key for key, value in FORMAT_ALSA.items()}
RATES = (44100, 48000, 88200, 96000, 176400, 192000)


def _parse_short_sinks(output: str) -> list[tuple[int, str]]:
    sinks: list[tuple[int, str]] = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        try:
            sinks.append((int(parts[0]), parts[1]))
        except ValueError:
            continue
    return sinks


def _parse_sink_inputs(output: str) -> list[dict]:
    """Parse `pactl list sink-inputs` and keep app/media names."""
    result: list[dict] = []
    for block in output.split("Sink Input #")[1:]:
        lines = block.splitlines()
        if not lines:
            continue
        try:
            index = int(lines[0].strip())
        except ValueError:
            continue
        app = ""
        media = ""
        module_id = None
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("application.name = "):
                app = stripped.split("=", 1)[1].strip().strip('"')
            elif stripped.startswith("media.name = "):
                media = stripped.split("=", 1)[1].strip().strip('"')
            elif stripped.startswith("pulse.module.id = "):
                raw = stripped.split("=", 1)[1].strip().strip('"')
                try:
                    module_id = int(raw)
                except ValueError:
                    module_id = None
        result.append({"index": index, "application": app, "media": media, "module_id": module_id})
    return result


def bluetooth_link(payload: object, nodes: dict, target: int | None) -> str:
    """Only diagnose a single running A2DP playback stream and known sinks."""
    running = [n for n, (_, state) in nodes.items() if state == "running"]
    if len(running) != 1 or not target or not isinstance(payload, list):
        return "unknown"
    sinks, destinations = set(), set()
    playback = False
    for obj in payload:
        if not isinstance(obj, dict) or not isinstance(obj.get("info"), dict):
            continue
        info = obj["info"]
        if obj.get("type") == "PipeWire:Interface:Link":
            if (info.get("output-node-id") == running[0] and info.get("state") == "active"
                    and type(info.get("input-node-id")) is int):
                destinations.add(info["input-node-id"])
        elif (obj.get("type") == "PipeWire:Interface:Node" and type(obj.get("id")) is int
              and isinstance(info.get("props"), dict)):
            role = info["props"].get("media.class")
            if role == "Audio/Sink":
                sinks.add(obj["id"])
            if obj["id"] == running[0] and role == "Stream/Output/Audio":
                playback = True
    if not playback or target not in sinks:
        return "unknown"
    if target in destinations:
        return "linked"
    # Filters, monitor nodes and incomplete snapshots are not evidence of a fault.
    return "diverted" if destinations and destinations <= sinks else "unknown"


def _parse_bluez_nodes(payload: object) -> dict[int, tuple[str, str]]:
    """Incoming audio nodes keyed by current ID, with object serial and state."""
    nodes = {}
    if not isinstance(payload, list):
        return nodes
    for obj in payload:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info")
        if not isinstance(info, dict):
            continue
        props = info.get("props")
        if not isinstance(props, dict):
            continue
        # With bluez5.media-source-role=playback the phone is a playback
        # stream. Never target a local sink, mpv or an outgoing BT device.
        if props.get("media.class") not in ("Audio/Source", "Stream/Output/Audio"):
            continue
        profile = props.get("api.bluez5.profile")
        if profile and profile != "a2dp-source":
            continue
        name = str(props.get("node.name", ""))
        if not profile and props.get("device.api") != "bluez5" and not name.startswith("bluez_input."):
            continue
        node_id = obj.get("id")
        if type(node_id) is int and node_id > 0:
            nodes[node_id] = (str(props.get("object.serial", "")), str(info.get("state", "")))
    return nodes


def _parse_active_bluetooth_codec(payload: object) -> Optional[str]:
    if not isinstance(payload, list):
        return None
    codecs: set[str] = set()
    for obj in payload:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info")
        if not isinstance(info, dict) or info.get("state") != "running":
            continue
        props = info.get("props")
        # PipeWire names the profile after the remote device's A2DP role.
        if not isinstance(props, dict) or props.get("api.bluez5.profile") != "a2dp-source":
            continue
        codec = props.get("api.bluez5.codec")
        if not isinstance(codec, str) or not codec:
            return None
        codecs.add(codec)
    return next(iter(codecs)) if len(codecs) == 1 else None


class CommandRunner:
    async def run(
        self,
        argv: list[str],
        *,
        timeout: float = 10.0,
        env: Optional[dict[str, str]] = None,
    ) -> tuple[int, str, str]:
        merged_env = os.environ.copy()
        if env:
            merged_env.update(env)
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=merged_env,
            )
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return (
                proc.returncode or 0,
                out.decode("utf-8", "replace"),
                err.decode("utf-8", "replace"),
            )
        except FileNotFoundError:
            return 127, "", f"{argv[0]}: not found"
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            raise
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            return 124, "", f"{argv[0]}: timeout"
        except Exception as exc:
            return 1, "", redact(exc)


RefreshCallback = Callable[[], Awaitable[None]]


class PipeWireAudio:
    def __init__(
        self,
        state,
        cache_dir: str | os.PathLike,
        runner: Optional[CommandRunner] = None,
    ):
        self.state = state
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.runner = runner or CommandRunner()
        self.devices: list[UsbDac] = []
        self.active: Optional[UsbDac] = None
        self.silent_node_id: Optional[int] = None
        self._monitor_task: asyncio.Task | None = None
        self._refresh_cb: Optional[RefreshCallback] = None
        self._last_raw: object = None
        self._graph_payload: object = None
        self._graph_at = 0.0
        self._link_cache = (None, "unknown")
        self.bluetooth_codec: Optional[str] = None
        self.bluetooth_nodes: dict[int, tuple[str, str]] = {}
        self._last_notify = 0.0
        self.ready = False
        self._test_lock = asyncio.Lock()
        self.room = ""
        self._peq: asyncio.subprocess.Process | None = None
        self.eq_module_id: Optional[int] = None
        self.eq_node_id: Optional[int] = None
        self.eq_sink_inputs: set[int] = set()
        self.eq_active = False
        self._compensation: float | None = None
        self._volume_lock = asyncio.Lock()
        self.fade = OutputFade(self)
        self.volume_source = "nextcloud"
        self.equalizer_error: Optional[str] = None
        self.format_error: Optional[str] = None
        self.actual_format = ""
        self.actual_rate = 0
        self.route_ready = False
        self.eq_gains = [0.0] * len(EQ_FREQS)

    async def wait_for_pipewire(self, timeout: float = 30.0) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            code, out, _ = await self.runner.run(["pactl", "info"], timeout=4)
            if code == 0 and "Server Name" in out:
                self.ready = True
                return True
            await asyncio.sleep(1.0)
        log.warning("PipeWire/PulseAudio session is not ready")
        return False

    async def ensure_silent_sink(self) -> Optional[int]:
        code, out, _ = await self.runner.run(["pactl", "list", "short", "sinks"])
        if code == 0 and any(name == SILENT_SINK for _, name in _parse_short_sinks(out)):
            return await self._find_node_id(SILENT_SINK)
        code, out, err = await self.runner.run(
            [
                "pactl",
                "load-module",
                "module-null-sink",
                f"sink_name={SILENT_SINK}",
                "sink_properties=device.description=Vega_Silent",
                "rate=48000",
                "channels=2",
            ],
            timeout=10,
        )
        if code != 0:
            log.warning("Cannot create silent sink: %s", redact(err.strip()))
            return None
        # Let the node appear in the graph.
        for _ in range(20):
            node_id = await self._find_node_id(SILENT_SINK)
            if node_id is not None:
                return node_id
            await asyncio.sleep(0.15)
        return None

    async def _find_node_id(self, node_name: str) -> Optional[int]:
        """Find the PipeWire node id, not the unrelated PulseAudio index."""
        code, out, _ = await self.runner.run(["pw-dump"], timeout=12)
        if code != 0:
            return None
        try:
            import json

            payload = json.loads(out)
        except ValueError:
            return None
        if not isinstance(payload, list):
            return None
        for obj in payload:
            if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = ((obj.get("info") or {}).get("props") or {})
            if isinstance(props, dict) and props.get("node.name") == node_name:
                try:
                    return int(obj.get("id"))
                except (TypeError, ValueError):
                    return None
        return None

    async def _graph(self, max_age: float = 0.0) -> object:
        """Return the PipeWire graph dump, reusing a recent one.

        Every refresh used to run `pw-dump` several times (devices, Bluetooth
        nodes, stream activity).  On a Zero 2W that is the difference between
        an idle player and a busy one.
        """
        now = time.monotonic()
        if self._graph_payload is not None and now - self._graph_at <= max_age:
            return self._graph_payload
        code, out, err = await self.runner.run(["pw-dump"], timeout=15)
        if code != 0:
            log.debug("pw-dump failed: %s", redact(err.strip()))
            self.bluetooth_codec = None
            self.bluetooth_nodes = {}
            self._graph_payload = None
            return None
        try:
            import json

            payload = json.loads(out)
        except ValueError as exc:
            log.warning("Cannot parse pw-dump: %s", redact(exc))
            self.bluetooth_codec = None
            self.bluetooth_nodes = {}
            self._graph_payload = None
            return None
        # A graph rebuild can remove the filter or reuse its numeric ID while
        # the filter process is still alive. Validate it in this same dump.
        missing_eq = self.eq_active and self.eq_node_id is not None and isinstance(payload, list) and not any(
            isinstance(obj, dict) and obj.get("type") == "PipeWire:Interface:Node"
            and obj.get("id") == self.eq_node_id
            and ((obj.get("info") or {}).get("props") or {}).get("node.name") == EQ_SINK
            for obj in payload)
        if missing_eq or (self._peq and self._peq.returncode is not None and self.eq_active):
            self.route_ready = False
            self.eq_active = False
        self._graph_payload = payload
        self._graph_at = time.monotonic()
        self.bluetooth_codec = _parse_active_bluetooth_codec(payload)
        self.bluetooth_nodes = _parse_bluez_nodes(payload)
        return payload

    async def list_dacs(self, max_age: float = 0.0) -> list[UsbDac]:
        payload = await self._graph(max_age=max_age)
        if payload is None:
            self.devices = []
            return []
        self._last_raw = payload
        self.devices = parse_pw_dump(payload, asound_root=Path("/proc/asound"))
        return self.devices

    async def start(self, refresh_cb: RefreshCallback) -> None:
        self._refresh_cb = refresh_cb
        await self.wait_for_pipewire()
        await self.ensure_silent_sink()
        await refresh_cb()
        self._monitor_task = asyncio.create_task(self._monitor_loop(), name="pw-monitor")

    async def stop(self) -> None:
        await self._stop_peq()
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except (asyncio.CancelledError, Exception):
                pass
        if self.fade.pending and not self.fade.busy:
            await self.fade.restore()

    async def _monitor_loop(self) -> None:
        while True:
            if self._refresh_cb:
                try:
                    await self._refresh_cb()
                except Exception as exc:
                    log.debug("audio refresh before monitor failed: %s", redact(exc))
            try:
                proc = await asyncio.create_subprocess_exec(
                    "pw-mon",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            except FileNotFoundError:
                log.warning("pw-mon not found; polling every 15 s")
                await self._poll_loop()
                return
            except Exception as exc:
                log.warning("pw-mon failed: %s", redact(exc))
                await asyncio.sleep(3)
                continue

            pending = False
            saw_data = False
            last_refresh = 0.0
            try:
                while True:
                    try:
                        chunk = await asyncio.wait_for(proc.stdout.read(65536), timeout=15.0)
                    except asyncio.TimeoutError:
                        if self._refresh_cb:
                            await self._refresh_cb()
                        continue
                    if not chunk:
                        break
                    pending = True
                    saw_data = True
                    # Coalesce bursts of graph changes (profile switch creates
                    # many nodes) into a single refresh.
                    await asyncio.sleep(0.25)
                    deadline = time.monotonic() + 0.5
                    while time.monotonic() < deadline:
                        try:
                            if not await asyncio.wait_for(proc.stdout.read(65536), timeout=0.05):
                                break
                        except asyncio.TimeoutError:
                            break
                    if pending and self._refresh_cb:
                        pending = False
                        wait = 1.0 - (time.monotonic() - last_refresh)
                        if wait > 0:
                            await asyncio.sleep(wait)
                        await self._refresh_cb()
                        last_refresh = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("pw-mon reader stopped: %s", redact(exc))
            finally:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            await asyncio.sleep(2 if saw_data else 10)

    async def recover_services(self) -> dict[str, str]:
        units = ("pipewire", "pipewire-pulse", "wireplumber")
        _, output, _ = await self.runner.run(["systemctl", "--user", "is-active", *units], timeout=6)
        statuses = dict(zip(units, output.splitlines()))
        failed = [unit for unit in units if statuses.get(unit) == "failed"]
        if failed:
            code, _, _ = await self.runner.run(
                ["systemctl", "--user", "--no-block", "start", *failed], timeout=6)
            log.warning("Audio service recovery: %s, result %s", failed, code)
        return statuses

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(15)
            if self._refresh_cb:
                await self._refresh_cb()

    async def _module_lines(self) -> list[tuple[int, str, str]]:
        code, out, _ = await self.runner.run(["pactl", "list", "modules", "short"], timeout=8)
        if code != 0:
            return []
        result = []
        for line in out.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t", 2)
            if len(parts) < 2:
                continue
            try:
                result.append((int(parts[0]), parts[1], parts[2] if len(parts) > 2 else ""))
            except (TypeError, ValueError):
                continue
        return result

    async def _find_eq_module(self) -> Optional[int]:
        for module_id, name, args in await self._module_lines():
            if name == "module-ladspa-sink" and "sink_name=vega_eq" in args:
                return module_id
        return None

    async def _stop_peq(self) -> None:
        proc, self._peq = self._peq, None
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 2)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                await proc.wait()

    async def _load_peq(self, dac: UsbDac, cfg: dict) -> bool:
        config = self.cache_dir / "vega-peq.conf"
        try:
            config.write_text(json.dumps(hifi.filter_config(cfg, dac.node_name, self.volume_percent(), self.room)), encoding="utf-8")
            self._peq = await asyncio.create_subprocess_exec(
                "pipewire", "-c", str(config.resolve()), stdout=asyncio.subprocess.DEVNULL)
            # Detect client readiness via Pulse. Resolve the graph id only once.
            for _ in range(10):
                await asyncio.sleep(0.25)
                if self._peq.returncode is not None:
                    break
                code, text, _ = await self.runner.run(["pactl", "list", "short", "sinks"], timeout=3)
                if code == 0 and any(name == EQ_SINK for _, name in _parse_short_sinks(text)):
                    self.eq_node_id = await self._find_node_id(EQ_SINK)
                    if self.eq_node_id is not None:
                        self.eq_active = True
                        return True
                    break
        except OSError as exc:
            log.warning("PEQ: %s", redact(exc))
        await self._stop_peq()
        self.equalizer_error = "Не удалось запустить параметрический фильтр. Выход без EQ"
        return False

    async def _unload_equalizer(self) -> None:
        await self._stop_peq()
        for module_id, name, args in await self._module_lines():
            if name == "module-ladspa-sink" and "sink_name=vega_eq" in args:
                await self.runner.run(["pactl", "unload-module", str(module_id)], timeout=8)
        self.eq_module_id = None
        self.eq_node_id = None
        self._compensation = None
        self.eq_sink_inputs = set()
        self.eq_active = False

    async def _sink_input_indices(self) -> set[int]:
        code, out, _ = await self.runner.run(
            ["pactl", "list", "sink-inputs"], timeout=8, env={"LC_ALL": "C"}
        )
        if code != 0:
            return set()
        return {item["index"] for item in _parse_sink_inputs(out)}

    @staticmethod
    def _eq_control_string(gains: list[float]) -> str:
        values = [max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, float(g))) for g in gains]
        return ",".join([f"{value:.2f}" for value in values] + [str(f) for f in EQ_FREQS])

    @staticmethod
    def eq_params_json(gains: list[float]) -> str:
        import json

        params: list[object] = []
        for index, value in enumerate(gains):
            params.extend([
                f"Band {index + 1} Gain [dB]",
                max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, float(value))),
            ])
        return json.dumps({"params": params}, ensure_ascii=False, separators=(",", ":"))

    async def _load_equalizer(
        self,
        dac: UsbDac,
        gains: list[float],
        rate: int,
        alsa_format: str,
    ) -> bool:
        await self._unload_equalizer()
        self.equalizer_error = None
        args = [
            "pactl", "load-module", "module-ladspa-sink",
            f"sink_name={EQ_SINK}",
            f"master={dac.node_name}",
            f"plugin={EQ_PLUGIN}",
            f"label={EQ_LABEL}",
            f"control={self._eq_control_string(gains)}",
            "channels=2",
            "sink_properties=device.description=Vega_Equalizer",
            "sink_input_properties=application.name=VegaEqualizer",
        ]
        pulse_format = ALSA_FORMAT.get(alsa_format.upper())
        if pulse_format:
            args.append(f"format={pulse_format}")
        if rate in RATES:
            args.append(f"rate={rate}")
        before_inputs = await self._sink_input_indices()
        code, out, err = await self.runner.run(args, timeout=15)
        if code != 0:
            self.equalizer_error = redact(err.strip()) or "Не удалось включить эквалайзер"
            log.warning("LADSPA sink failed: %s", self.equalizer_error)
            return False
        try:
            self.eq_module_id = int(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            self.eq_module_id = None
        for _ in range(60):
            node_id = await self._find_node_id(EQ_SINK)
            if node_id is not None:
                self.eq_node_id = node_id
                self.eq_sink_inputs = (await self._sink_input_indices()) - before_inputs
                self.eq_active = True
                self.equalizer_error = None
                return True
            await asyncio.sleep(0.1)
        self.equalizer_error = "Эквалайзер загрузился, но его sink не появился"
        if self.eq_module_id is not None:
            await self.runner.run(["pactl", "unload-module", str(self.eq_module_id)], timeout=8)
        self.eq_module_id = None
        self.eq_active = False
        return False

    async def _set_clock_rate(self, rate: int) -> None:
        await self.runner.run(
            ["pw-metadata", "-n", "settings", "0", "clock.force-rate", str(rate if rate in RATES else 0)],
            timeout=8,
        )

    async def _apply_device_format(self, dac: UsbDac, alsa_format: str, rate: int) -> tuple[str, int, str]:
        if dac.device_id is None:
            return "", 0, "У ЦАП нет device.id — формат не применить"
        fmt = alsa_format.upper() if alsa_format and alsa_format != "auto" else "UNKNOWN"
        wanted_rate = int(rate) if int(rate) in RATES else 0
        import json

        payload = json.dumps(
            {"params": ["audio.format", fmt, "audio.rate", wanted_rate]},
            separators=(",", ":"),
        )
        code, _, err = await self.runner.run(
            ["pw-cli", "set-param", str(dac.device_id), "Props", payload], timeout=10
        )
        if code != 0:
            return "", 0, redact(err.strip()) or "Не удалось задать формат ЦАПа"
        await asyncio.sleep(0.45)
        payload_obj = await self._graph()
        actual_format, actual_rate = parse_device_audio_state(payload_obj, dac.device_id)
        if actual_format:
            dac.actual_format = actual_format
        if actual_rate:
            dac.actual_rate = actual_rate
        error = ""
        if fmt != "UNKNOWN" and actual_format.upper() != fmt:
            error = f"ЦАП не подтвердил формат {fmt} (сейчас {actual_format or 'нет данных'})"
        elif wanted_rate and actual_rate != wanted_rate:
            error = f"ЦАП не подтвердил частоту {wanted_rate} Гц (сейчас {actual_rate or 'нет данных'})"
        if error:
            fallback = json.dumps(
                {"params": ["audio.format", "UNKNOWN", "audio.rate", 0]},
                separators=(",", ":"),
            )
            await self.runner.run(
                ["pw-cli", "set-param", str(dac.device_id), "Props", fallback], timeout=10
            )
            await asyncio.sleep(0.4)
            return "", 0, error
        self.actual_format = actual_format
        self.actual_rate = actual_rate
        return self.actual_format, self.actual_rate, ""

    async def configure_output(
        self,
        dac: Optional[UsbDac],
        gains: list[float],
        alsa_format: str,
        rate: int,
    ) -> dict:
        """Rebuild the whole output path: DAC format → EQ sink → default."""
        self.eq_gains = [
            max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, float(g))) for g in gains[: len(EQ_FREQS)]
        ]
        if len(self.eq_gains) < len(EQ_FREQS):
            self.eq_gains.extend([0.0] * (len(EQ_FREQS) - len(self.eq_gains)))
        self.equalizer_error = None
        self.format_error = None
        self.route_ready = False
        if dac and (not self.active or dac.uid != self.active.uid):
            await self.fade.hold(dac)
        await self._unload_equalizer()
        if dac is None:
            self.active = None
            self.actual_format = ""
            self.actual_rate = 0
            await self._set_clock_rate(0)
            node_id = await self.ensure_silent_sink()
            sink_name = SILENT_SINK
            self.silent_node_id = node_id
        else:
            self.active = dac
            await self._set_clock_rate(rate)
            actual_format, actual_rate, fmt_error = await self._apply_device_format(
                dac, alsa_format, rate
            )
            if fmt_error:
                await self._set_clock_rate(0)
            self.format_error = fmt_error or None
            self.actual_format = actual_format
            self.actual_rate = actual_rate
            # Reopening the ALSA device for a new format may recreate its node.
            # Refresh the physical identity before using node_id for volume.
            try:
                fresh = await self.list_dacs(max_age=0 if fmt_error else 0.5)
                for item in fresh:
                    if item.uid == dac.uid:
                        dac.node_id = item.node_id
                        dac.node_name = item.node_name
                        dac.state = item.state
                        dac.live_mode = item.live_mode
                        # A re-created node may have a different card number. Never
                        # sample the previous device's PCM status after a handoff.
                        dac.alsa_card = item.alsa_card
                        dac.device_id = item.device_id
                        if item.actual_format:
                            dac.actual_format = item.actual_format
                            self.actual_format = item.actual_format
                        if item.actual_rate:
                            dac.actual_rate = item.actual_rate
                            self.actual_rate = item.actual_rate
                        break
                else:
                    log.warning("Selected DAC disappeared while applying its format")
                    self.active = None
                    return self.output_state()
            except Exception as exc:
                log.warning("Could not verify DAC after format change: %s", redact(exc))
                self.active = None
                return self.output_state()
            # ALSA may have reset the scalar or recreated the node.
            await self.fade.hold(dac)
            cfg = hifi.options(self.state.settings.get("hifi", {}))
            if cfg["mode"] == "direct":
                eq_ok = False
            elif cfg["mode"] == "parametric":
                eq_ok = await self._load_peq(dac, cfg)
            else:
                eq_ok = await self._load_equalizer(
                    dac, hifi.graphic_gains(self.eq_gains, cfg["loudness"], self.volume_percent()),
                    self.actual_rate, self.actual_format)
            if eq_ok and self.eq_node_id is not None:
                node_id = self.eq_node_id
                sink_name = EQ_SINK
            else:
                node_id = dac.node_id
                sink_name = dac.node_name
                self.eq_active = False
        if node_id is None:
            log.warning("No route target available")
            return self.output_state()
        code, _, err = await self.runner.run(["wpctl", "set-default", str(node_id)], timeout=8)
        if code != 0:
            log.warning("wpctl set-default failed: %s", redact(err.strip()))
            self.route_ready = False
            return self.output_state()
        if dac is None:
            self.silent_node_id = node_id
        if not await self.apply_volume(dac.node_id if dac is not None else node_id):
            log.warning("Cannot apply volume or mute to selected output")
            return self.output_state()
        self.route_ready = await self.move_streams(sink_name, skip_eq=bool(dac and self.eq_active))
        return self.output_state()

    def output_state(self) -> dict:
        return {
            "equalizer_active": self.eq_active,
            "equalizer_error": self.equalizer_error,
            "format_error": self.format_error,
            "actual_format": self.actual_format,
            "actual_rate": self.actual_rate,
            "route_ready": self.route_ready,
            "bands": EQ_FREQS,
            "gains": self.eq_gains,
        }

    async def set_equalizer(self, gains: list[float]) -> bool:
        self.eq_gains = [
            max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, float(g))) for g in gains[: len(EQ_FREQS)]
        ]
        if len(self.eq_gains) < len(EQ_FREQS):
            self.eq_gains.extend([0.0] * (len(EQ_FREQS) - len(self.eq_gains)))
        if not self.eq_active or self.eq_node_id is None:
            return True
        cfg = hifi.options(self.state.settings.get("hifi", {}))
        if cfg["mode"] != "graphic":
            return True
        payload = self.eq_params_json(hifi.graphic_gains(self.eq_gains, cfg["loudness"], self.volume_percent()))
        code, _, err = await self.runner.run(
            ["pw-cli", "set-param", str(self.eq_node_id), "Props", payload], timeout=8
        )
        if code != 0:
            self.equalizer_error = redact(err.strip()) or "Не удалось изменить эквалайзер"
            return False
        self.equalizer_error = None
        return True

    async def set_route(self, dac: Optional[UsbDac]) -> Optional[str]:
        info = await self.configure_output(
            dac,
            self.eq_gains,
            str(self.state.settings.get("dac_format", "auto")),
            int(self.state.settings.get("dac_rate", 0) or 0),
        )
        if info.get("equalizer_active"):
            return EQ_SINK
        return dac.node_name if dac else SILENT_SINK

    def volume_percent(self) -> int:
        settings = self.state.settings
        volume = min(settings.get("max_volume", 100), max(0, int(settings.get("volume", 40))))
        return round(volume * settings.get("source_levels", {}).get(self.volume_source, 100) / 100)

    async def use_source(self, source: str) -> None:
        if source == self.volume_source or source not in hifi.SOURCES:
            return
        before = self.volume_percent()
        self.volume_source = source
        if self.active and before != self.volume_percent():
            await self.apply_volume(self.active.node_id)

    async def _update_loudness(self, cfg: dict, volume: int) -> None:
        if not cfg["loudness"] or cfg["mode"] == "direct" or not self.eq_active or self.eq_node_id is None:
            return
        scale = hifi.compensation(volume)
        if self._compensation == scale:
            return
        if cfg["mode"] == "parametric":
            payload = json.dumps({"params": hifi.loudness_params(cfg, volume)})
        else:
            payload = self.eq_params_json(hifi.graphic_gains(self.eq_gains, True, volume))
        node = self.eq_node_id
        code, _, err = await self.runner.run(["pw-cli", "set-param", str(node), "Props", payload], timeout=3)
        if node != self.eq_node_id:
            return
        if code:
            self.equalizer_error = "Не удалось изменить тонкомпенсацию"
            log.warning("Loudness: %s", redact(err.strip()))
        else:
            self._compensation = scale
            if self.equalizer_error == "Не удалось изменить тонкомпенсацию":
                self.equalizer_error = None

    async def apply_volume(self, node_id: Optional[int] = None) -> bool:
        async with self._volume_lock:
            ok = await self._set_volume(node_id)
            if not ok:
                self.route_ready = False
            return ok

    async def _set_volume(self, node_id: Optional[int]) -> bool:
        if node_id is None:
            if self.active is not None:
                node_id = self.active.node_id
            else:
                node_id = await self.ensure_silent_sink()
        if node_id is None:
            return False
        volume = self.volume_percent()
        muted = bool(self.state.settings.get("muted", False))
        cfg = hifi.options(self.state.settings.get("hifi", {}))
        balance = 0 if cfg["mode"] == "direct" else cfg["balance"]
        applied = False
        if self.active and self.active.node_id == node_id:
            left, right = hifi.channels(volume, balance)
            code, _, _ = await self.runner.run(
                ["pactl", "set-sink-volume", self.active.node_name, f"{left}%", f"{right}%"], timeout=8)
            applied = code == 0
        if not applied:
            code, _, _ = await self.runner.run(["wpctl", "set-volume", str(node_id), f"{volume}%"], timeout=8)
            applied = code == 0
        # Never unmute a reconnected device at an unknown hardware volume.
        mute_code, _, _ = await self.runner.run(
            ["wpctl", "set-mute", str(node_id), "1" if muted or not applied else "0"], timeout=8)
        if not applied or mute_code:
            return False
        await self._update_loudness(cfg, volume)
        return True

    async def move_streams(self, sink_name: str, *, skip_eq: bool = False) -> bool:
        code, out, _ = await self.runner.run(
            ["pactl", "list", "sink-inputs"], timeout=8, env={"LC_ALL": "C"}
        )
        inputs = _parse_sink_inputs(out)
        if code != 0 or (out.strip() and not inputs):
            log.warning("Cannot list playback streams for output switch")
            return False
        failed = set()
        for item in inputs:
            if skip_eq:
                name = f"{item.get('application', '')} {item.get('media', '')}".lower()
                if (
                    item["index"] in self.eq_sink_inputs
                    or (item.get("module_id") is not None and item.get("module_id") == self.eq_module_id)
                    or EQ_APP_NAME.lower() in name
                    or "vega equalizer" in name
                ):
                    continue
            code, _, _ = await self.runner.run(
                ["pactl", "move-sink-input", str(item["index"]), sink_name], timeout=8
            )
            if code:
                failed.add(str(item["index"]))
        if not failed:
            return True

        # A stream may have ended or moved automatically during the switch.
        # Compare Pulse indices only. PipeWire node IDs are a different namespace.
        code, out, _ = await self.runner.run(["pactl", "list", "short", "sink-inputs"], timeout=8)
        if code:
            log.warning("Cannot recheck playback streams after failed move")
            return False
        remaining = set()
        for line in out.splitlines():
            fields = line.split()
            if not fields:
                continue
            if len(fields) < 2 or not fields[0].isdigit():
                log.warning("Cannot parse playback streams after failed move")
                return False
            if fields[0] in failed:
                remaining.add(fields[1])
        if not remaining:
            return True
        code, out, _ = await self.runner.run(["pactl", "list", "short", "sinks"], timeout=8)
        if not code:
            for line in out.splitlines():
                fields = line.split()
                if len(fields) >= 2 and fields[1] == sink_name and remaining == {fields[0]}:
                    return True
        log.warning("Playback stream did not reach the selected output")
        return False

    async def list_bluez_nodes(self) -> list[int]:
        await self._graph(max_age=2.0)
        return list(self.bluetooth_nodes)

    @property
    def graph_time(self) -> float:
        return self._graph_at if isinstance(self._graph_payload, list) else 0.0

    def output_link(self, dac: UsbDac | None, now: float) -> str:
        if not dac or not self.graph_time or now - self.graph_time > 20:
            return "unknown"
        target = self.eq_node_id if self.eq_active else dac.node_id
        key = (self.graph_time, target)
        if self._link_cache[0] != key:
            self._link_cache = (key, bluetooth_link(self._graph_payload, self.bluetooth_nodes, target))
        return self._link_cache[1]

    @property
    def bluetooth_running(self) -> bool:
        """A running node is a fallback when BlueZ has no playback status."""
        return any(state == "running" for _, state in self.bluetooth_nodes.values())

    async def bluetooth_graph_active(self) -> bool:
        await self._graph(max_age=2.0)
        return self.bluetooth_running

    async def set_bluetooth_muted(self, muted: bool, node_ids: Optional[list[int]] = None) -> bool:
        ids = node_ids if node_ids is not None else await self.list_bluez_nodes()
        success = True
        for node_id in ids:
            code, _, _ = await self.runner.run(
                ["wpctl", "set-mute", str(node_id), "1" if muted else "0"], timeout=8
            )
            if code != 0:
                log.warning("BT mute=%s node=%d wpctl failed (exit %d)", muted, node_id, code)
                success = False
        return success

    async def _make_test_wav(self, channel: str) -> Path:
        path = self.cache_dir / f"channel-{channel}.wav"
        if path.exists():
            return path
        sample_rate = 48000
        duration = 1.8
        freq = 440.0
        frames = int(sample_rate * duration)
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(2)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate)
            data = bytearray()
            for i in range(frames):
                t = i / sample_rate
                fade = min(1.0, t / 0.06, (duration - t) / 0.12)
                amplitude = int(0.22 * 32767 * max(0.0, fade) * math.sin(2 * math.pi * freq * t))
                left = amplitude if channel == "left" else 0
                right = amplitude if channel == "right" else 0
                data.extend(struct.pack("<hh", left, right))
            wav.writeframes(bytes(data))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path

    async def play_channel_test(self, channel: str) -> tuple[bool, str]:
        if channel not in ("left", "right"):
            return False, "Неизвестный канал"
        if self.active is None:
            return False, "USB-ЦАП не выбран"
        if self.state.settings.get("muted"):
            return False, "Звук выключен (mute)"
        async with self._test_lock:
            wav = await self._make_test_wav(channel)
            code, _, err = await self.runner.run(
                [
                    "mpv",
                    "--no-video",
                    "--no-terminal",
                    "--really-quiet",
                    "--ao=pulse",
                    "--audio-channels=stereo",
                    "--volume=100",
                    "--length=1.8",
                    str(wav),
                ],
                timeout=8,
                env={"PULSE_SINK": self.active.node_name},
            )
            if code != 0:
                return False, redact(err.strip()) or "Не удалось воспроизвести тест"
            return True, "OK"
