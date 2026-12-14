"""Short, explicitly requested signal checks. Never store PCM or change routing."""
from __future__ import annotations

import asyncio
import time

from .devices import negotiated_format
from .health import pcm_position
from .meter import OutputMeter


def stream_info(payload: object, pid: int | None, bt_ids: set[int] | None,
                target: int, age: float) -> dict:
    """Identify just the selected producer in a recent cached graph."""
    if not isinstance(payload, list) or not 0 <= age <= 20:
        return {}
    producers, links = [], []
    for obj in payload:
        if not isinstance(obj, dict) or not isinstance(obj.get("info"), dict):
            continue
        info = obj["info"]
        if obj.get("type") == "PipeWire:Interface:Link" and info.get("state") == "active":
            links.append((info.get("output-node-id"), info.get("input-node-id")))
        if obj.get("type") != "PipeWire:Interface:Node" or type(obj.get("id")) is not int:
            continue
        props = info.get("props")
        if not isinstance(props, dict) or info.get("state") != "running":
            continue
        if bt_ids is not None:
            if obj["id"] not in bt_ids:
                continue
        elif (not pid or props.get("media.class") != "Stream/Output/Audio"
              or str(props.get("application.process.id")) != str(pid)):
            continue
        producers.append((obj["id"], info))
    if len(producers) != 1:
        return {}
    node, info = producers[0]
    fmt, rate, _ = negotiated_format(info)
    return {"format": fmt, "rate": rate, "linked": (node, target) in links, "age_s": round(age, 1)}


async def _frames(meter: OutputMeter, until: float) -> list:
    queue = meter.subscribe()
    frames = []
    try:
        while time.monotonic() < until:
            try:
                frame = await asyncio.wait_for(queue.get(), until - time.monotonic())
            except asyncio.TimeoutError:
                break
            if frame["status"] != "live":
                break
            frames.append((time.monotonic(), frame["peaks"]))
    finally:
        meter.unsubscribe(queue)
    return frames


def _window(frames: list) -> list:
    if len(frames) < 5 or frames[-1][0] - frames[0][0] < .35:
        return []
    return [max(row[1][channel] for row in frames) for channel in (0, 1)]


async def measure(output: OutputMeter, eq: OutputMeter | None, card: str | None) -> dict:
    first = pcm_position(card)
    start = time.monotonic()
    until = start + 2
    taps = [output] if eq is None else [output, eq]
    windows = await asyncio.gather(*(_frames(tap, until) for tap in taps))
    last = pcm_position(card)
    pcm = "unknown"
    if first is not None and last is not None:
        if first != last:
            pcm = "moving"
        elif time.monotonic() - start >= 1.5:
            pcm = "unchanged"
    result = {"pcm": pcm, "output_dbfs": _window(windows[0]), "eq_dbfs": None}
    if eq is not None:
        # Only compare levels acquired in a common interval. A missing tap
        # must not turn a measured level on the other tap into presumed silence.
        if all(_window(w) for w in windows):
            start = max(w[0][0] for w in windows)
            stop = min(w[-1][0] for w in windows)
            windows = [[row for row in w if start <= row[0] <= stop] for w in windows]
        result["output_dbfs"], result["eq_dbfs"] = map(_window, windows)
    return result


def describe(result: dict) -> list[str]:
    stream = result["stream"]
    lines = [result["source"] + " · " + result["activity"]]
    if stream:
        node = "Поток PipeWire"
        if stream["rate"]:
            node += f' · {stream["format"]} · {stream["rate"]/1000:g} кГц'
        lines.append(node + (" · связь с входом есть" if stream["linked"] else " · прямая связь не подтверждена"))
    else:
        lines.append("Нет однозначных данных об узле источника")
    before, after = result["eq_dbfs"], result["output_dbfs"]
    for title, peaks in (("Вход EQ", before), ("Выход PipeWire", after)):
        if peaks is None:
            continue
        value = "нет измерения"
        if peaks:
            values = ["≤−72" if peak <= -72 else str(peak) for peak in peaks]
            value = "Л " + values[0] + " / П " + values[1] + " дБFS"
        lines.append(title + " · " + value)
    lines.append("ALSA · " + {"moving":"указатель движется", "unchanged":"нет сдвига за время замера",
                               "unknown":"нет данных об указателе"}[result["pcm"]])
    if not after:
        advice = "Выход измерить не удалось. Повторите проверку во время воспроизведения."
    elif max(after) <= -72:
        if before and max(before) > -60:
            advice = "На входе EQ есть сигнал, на выходе тихо. Проверьте обработку и маршрут до ЦАПа."
        else:
            advice = "На выходе тихо. Проверьте источник и повторите на громком фрагменте."
    elif result["pcm"] == "unchanged":
        advice = "Есть цифровой сигнал. Повторите замер. Если указатель снова стоит, восстановите маршрут."
    elif result["pcm"] == "moving":
        advice = "Цифровой сигнал есть, ALSA работает. Если звука нет, проверьте ЦАП, кабель и вход усилителя."
    else:
        advice = "Цифровой сигнал есть. Передачу данных через ALSA подтвердить не удалось."
    lines.append(advice)
    return lines
