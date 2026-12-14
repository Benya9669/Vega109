#!/usr/bin/env python3
"""Optional GPIO, IR and display remote, independent of the audio process."""
import argparse
from contextlib import ExitStack
import logging
import re
import signal
import select
import time


class Encoder:
    def __init__(self, value: int):
        self.value = value
        self.steps = 0

    def turn(self, bit: int, high: bool) -> int:
        before = self.value
        self.value = before | bit if high else before & ~bit
        if before == self.value:
            return 0
        self.steps += 1 if (before, self.value) in ((0,1),(1,3),(3,2),(2,0)) else -1
        if abs(self.steps) < 4:
            return 0
        delta = self.steps // 4
        self.steps = 0
        return delta


def screen(port: int):
    from luma.core.interface.serial import i2c
    from luma.core.render import canvas
    from luma.oled.device import ssd1306
    from PIL import ImageFont
    display = ssd1306(i2c(port=port, address=0x3c))
    font = ImageFont.truetype("DejaVuSans.ttf", 12)

    def paint(s: dict) -> None:
        with canvas(display) as draw:
            lines = [s.get("input", s["source"]), s["artist"], s["title"],
                     "Mute" if s["muted"] else f'Громкость {s["volume"]}%']
            for row, text in enumerate(lines):
                draw.text((0,row*16), str(text or "")[:24], font=font, fill="white")
    return paint


SOURCES = ("auto", "nextcloud", "bluetooth", "radio", "airplay", "spotify", "dlna")
INDICATORS = ("playing", "muted", "output", "offline", "bluetooth", "library", "external")


def command(name: str) -> dict:
    if name in SOURCES:
        return {"action": "source", "value": name}
    if name in ("up", "down"):
        return {"action": "adjust", "value": 1 if name == "up" else -1}
    return {"action": name}


class Controls:
    def __init__(self, buttons, encoder, initial):
        self.buttons = buttons
        self.encoder = encoder
        self.wheel = Encoder(initial)
        self.last = {}

    def press(self, key, name, now, repeat=False):
        if not name or (repeat and name not in ("up", "down")):
            return None
        delay = .12 if name in ("up", "down") else .23
        if now - self.last.get(key, -1) < delay:
            return None
        self.last[key] = now
        return command(name)

    def edges(self, events):
        delta, actions = 0, []
        for event in events:
            pin = event.line_offset
            high = event.event_type == event.Type.RISING_EDGE
            if pin in self.encoder:
                delta += self.wheel.turn(1 << self.encoder.index(pin), high)
            elif not high:
                action = self.press(pin, self.buttons.get(pin), event.timestamp_ns / 1e9)
                if action:
                    actions.append(action)
        if delta:
            actions.append({"action": "adjust", "value": max(-3, min(3, delta))})
        return actions

    def infrared(self, events):
        from evdev import ecodes as keys
        mapping = {
            keys.KEY_PLAYPAUSE: "toggle", keys.KEY_PLAY: "play", keys.KEY_PAUSE: "pause",
            keys.KEY_OK: "toggle", keys.KEY_NEXTSONG: "next", keys.KEY_PREVIOUSSONG: "previous",
            keys.KEY_NEXT: "next", keys.KEY_PREVIOUS: "previous",
            keys.KEY_VOLUMEUP: "up", keys.KEY_VOLUMEDOWN: "down", keys.KEY_MUTE: "toggle_mute",
        }
        for i, source in enumerate(SOURCES, 1):
            mapping[getattr(keys, f"KEY_{i}")] = source
            mapping[getattr(keys, f"KEY_NUMERIC_{i}")] = source
        for event in events:
            if event.type == keys.EV_KEY and event.value in (1, 2):
                action = self.press(("ir", event.code), mapping.get(event.code),
                                    event.timestamp(), repeat=event.value == 2)
                if action:
                    yield action


class Indicators:
    def __init__(self, leds, amp, delay):
        self.leds, self.amp, self.delay = leds, amp, delay
        self.until = 0.

    def pins(self, state: dict | None, now: float) -> dict[int, bool]:
        s = state or {}
        signals = {"offline": state is None, "playing": s.get("playing") and s.get("output"),
                   "muted": s.get("muted"), "output": s.get("output"),
                   "bluetooth": s.get("source") == "bluetooth",
                   "library": s.get("source") == "nextcloud",
                   "external": s.get("source") in SOURCES[3:]}
        result = {pin: bool(signals[name]) for name, pin in self.leds.items()}
        if self.amp is not None:
            # Positive logic only. A stale/legacy controller cannot switch it on.
            if not s.get("output") or type(s.get("amp_request")) is not bool or s.get("route_fault"):
                self.until = 0
            elif s["amp_request"] and not s["muted"] and s["playing"] and s["volume"] > 0:
                self.until = now + self.delay
            result[self.amp] = now < self.until
        return result


def options(argv=None):
    parser = argparse.ArgumentParser(description="Внешняя панель Vega")
    parser.add_argument("--chip")
    parser.add_argument("--buttons", type=int, nargs=3, metavar=("PREV", "TOGGLE", "NEXT"))
    parser.add_argument("--encoder", type=int, nargs=2)
    parser.add_argument("--source", nargs=2, action="append", default=[], metavar=("MODE", "GPIO"))
    parser.add_argument("--led", nargs=2, action="append", default=[], metavar=("STATE", "GPIO"))
    parser.add_argument("--amp", type=int, metavar="GPIO")
    parser.add_argument("--amp-delay", type=int, default=30, metavar="SECONDS")
    parser.add_argument("--ir", metavar="/dev/input/eventN")
    parser.add_argument("--oled", type=int, metavar="I2C_BUS")
    parser.add_argument("--touch", metavar="/dev/input/eventN")
    parser.add_argument("--tft", metavar="/dev/fbN")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--check", action="store_true", help="проверить параметры без доступа к оборудованию")
    args = parser.parse_args(argv)
    for pairs, valid in ((args.source, SOURCES), (args.led, INDICATORS)):
        if len(dict(pairs)) != len(pairs) or any(k not in valid or not n.isdecimal() or len(n)>5 for k,n in pairs):
            parser.error("Нужны разные имена и номера линий для " + ", ".join(valid))
    pins = list(args.buttons or []) + list(args.encoder or [])
    pins.extend(int(n) for _,n in args.source + args.led)
    if args.amp is not None:
        pins.append(args.amp)
    if (len(set(pins)) != len(pins) or any(p < 0 for p in pins) or bool(pins) != bool(args.chip)
            or not (pins or args.ir or args.oled is not None or args.tft)):
        parser.error("Укажите устройства и разные смещения GPIO на одном чипе")
    if not 1 <= args.port <= 65535 or not 1 <= args.amp_delay <= 3600 or (args.oled or 0) < 0:
        parser.error("Проверьте порт, шину I²C и задержку усилителя (1–3600 с)")
    for device in (args.ir, args.touch):
        if device and not re.fullmatch(r"/dev/input/(event[0-9]+|by-(?:id|path)/[^/]+)", device):
            parser.error("Укажите устройство ввода ИК-приёмника или сенсора")
    if args.touch and (not args.tft or args.touch == args.ir):
        parser.error("Для сенсора нужен TFT и отдельное устройство ввода")
    if args.tft and not re.fullmatch("/dev/fb[0-9]+", args.tft):
        parser.error("Укажите отдельный framebuffer TFT")
    return args


def gpio(stack, chip, inputs, outputs):
    import gpiod
    from gpiod.line import Edge, Bias, Direction, Value
    config = {}
    if inputs:
        config[tuple(inputs)] = gpiod.LineSettings(direction=Direction.INPUT,
                                                 edge_detection=Edge.BOTH, bias=Bias.PULL_UP)
    if outputs:
        config[tuple(outputs)] = gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE)
    request = stack.enter_context(gpiod.request_lines(chip, consumer="vega-panel", config=config))

    def write(pins):
        request.set_values({pin: Value.ACTIVE if on else Value.INACTIVE for pin, on in pins.items()})

    if outputs:
        stack.callback(write, dict.fromkeys(outputs, False))
    return request, write, Value.ACTIVE


def run(args, stack, client):
    buttons = dict(zip(args.buttons or [], ("previous", "toggle", "next")))
    buttons.update({int(pin): source for source, pin in args.source})
    encoder = args.encoder or []
    inputs = list(buttons) + encoder
    indicators = Indicators({key: int(n) for key, n in args.led}, args.amp, args.amp_delay)
    outputs = indicators.pins(None, 0)
    paint = screen(args.oled) if args.oled is not None else None
    tft = None
    if args.tft:
        from vega_tft import Framebuffer, Display
        target = Framebuffer(args.tft)
        stack.callback(target.close)
        tft = Display(target, client)
    watch, initial = [], 0
    if args.chip:
        request, write, high = gpio(stack, args.chip, inputs, outputs)
        if inputs:
            watch.append(request.fd)
            initial = sum(1 << i for i, pin in enumerate(encoder) if request.get_value(pin) == high)
    ir = None
    if args.ir:
        from evdev import InputDevice
        ir = InputDevice(args.ir)
        stack.callback(ir.close)
        watch.append(ir.fd)
    if args.touch:
        from evdev import InputDevice
        from vega_tft import Touch
        sensor = InputDevice(args.touch)
        stack.callback(sensor.close)
        watch.append(sensor.fd)
        touch = Touch(sensor, tft.renderer)
    controls = Controls(buttons, encoder, initial)
    refresh = 0.
    while True:
        timeout = max(0., refresh-time.monotonic()) if paint or outputs or tft else None
        ready = select.select(watch, [], [], timeout)[0]
        actions = []
        if inputs and request.fd in ready:
            actions.extend(controls.edges(request.read_edge_events()))
        if ir and ir.fd in ready:
            actions.extend(controls.infrared(ir.read()))
        if args.touch and sensor.fd in ready:
            actions.extend(command(name) for name in touch.tap(sensor.read()))
        if not actions and (timeout is None or time.monotonic() < refresh):
            continue
        try:
            for action in actions[:4] or [None]:
                data = client.state(action)
        except (OSError, ValueError) as exc:
            logging.warning("Панель не получила ответ Vega (%s)", type(exc).__name__)
            data = None
        if outputs:
            write(indicators.pins(data, time.monotonic()))
        if paint and data:
            paint(data)
        if tft:
            tft.update(data)
        refresh = time.monotonic() + (1.5 if tft or outputs else 3)


def main() -> None:
    args = options()
    if args.check:
        logging.warning("Параметры панели верны. Оборудование не проверялось.")
        return
    from vega_local import Controller
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with ExitStack() as stack:
            run(args, stack, Controller(args.port))
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
