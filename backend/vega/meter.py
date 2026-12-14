"""On-demand, shared, read-only peak monitor for the selected USB sink."""
from __future__ import annotations

import asyncio
import logging
import math
import struct
import time
from collections.abc import Callable

log = logging.getLogger("vega.meter")
RATE = 32000
BLOCK = RATE // 10
# Analyse the last 16 ms of each 100 ms frame. Peaks use the entire frame.
WINDOW = 512
COEFF = tuple(2 * math.cos(2 * math.pi * hz / RATE) for hz in
              (63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 14000))


def dbfs(sample: float) -> float:
    return round(min(0, max(-72, 20 * math.log10(max(1, sample) / 32768))), 1)


def analyse(data: bytes) -> dict:
    samples = struct.unpack(f"<{BLOCK * 2}h", data)
    left, right = samples[::2], samples[1::2]
    peaks = [dbfs(max(max(ch), -min(ch))) for ch in (left, right)]
    mono = [(a + b) / 2 for a, b in zip(left[-WINDOW:], right[-WINDOW:])]
    bands = []
    for c in COEFF:
        a = b = 0.0
        for x in mono:
            a, b = x + c * a - b, a
        power = a * a + b * b - c * a * b
        bands.append(dbfs(2 * math.sqrt(max(0, power)) / WINDOW))
    return {"status": "live", "peaks": peaks, "bands": bands}


class OutputMeter:
    def __init__(self, sink: Callable[[], str | None]):
        self.sink = sink
        self.listeners: set[asyncio.Queue] = set()
        self.task: asyncio.Task | None = None
        self.held = [-72.0, -72.0]
        self.hold_until = [0.0, 0.0]
        self.last_frame = 0.0
        self.peaks: list[float] = []

    def subscribe(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=1)
        self.listeners.add(queue)
        if not self.task or self.task.done():
            self.task = asyncio.create_task(self._run(), name="output-meter")
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.listeners.discard(queue)

    def publish(self, frame: dict) -> None:
        if frame.get("status") == "live":
            now = time.monotonic()
            self.last_frame = now
            self.peaks = frame["peaks"]
            for i,peak in enumerate(self.peaks):
                if peak >= self.held[i] or now >= self.hold_until[i]:
                    self.held[i] = peak
                    self.hold_until[i] = now + .9
            frame = {**frame, "held": self.held.copy()}
        else:
            self.peaks = []
            self.hold_until = [0.0, 0.0]
        for queue in self.listeners:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(frame)

    async def close(self) -> None:
        self.listeners.clear()
        if self.task:
            await self.task

    async def _run(self) -> None:
        while self.listeners:
            sink = self.sink()
            if not sink:
                self.publish({"status": "idle"})
                await asyncio.sleep(1)
                continue
            self.hold_until = [0.0, 0.0]
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=2",
                    "--channel-map=front-left,front-right", "--latency-msec=80",
                    f"--device={sink}.monitor", stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                while self.listeners and self.sink() == sink:
                    data = await asyncio.wait_for(proc.stdout.readexactly(BLOCK * 4), 2)
                    if self.sink() == sink:
                        self.publish(analyse(data))
            except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError) as exc:
                log.debug("Output monitor unavailable: %s", type(exc).__name__)
                self.publish({"status": "unavailable"})
            finally:
                if proc and proc.returncode is None:
                    try:
                        proc.terminate()
                        await asyncio.wait_for(proc.communicate(), 1)
                    except (ProcessLookupError, asyncio.TimeoutError):
                        if proc.returncode is None:
                            proc.kill()
                        await proc.wait()
            if self.listeners and self.sink() == sink:
                await asyncio.sleep(2)
