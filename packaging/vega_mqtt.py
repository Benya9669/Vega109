#!/usr/bin/env python3
"""Opt-in local Vega bridge for Home Assistant MQTT discovery (Paho 2.x)."""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import signal
import threading
import time

MODES = {"Авто": "auto", "Медиатека": "nextcloud", "Bluetooth": "bluetooth",
         "Радио": "radio", "AirPlay": "airplay", "Spotify": "spotify", "DLNA": "dlna"}
BUTTONS = {"play": "Воспроизвести", "pause": "Пауза", "previous": "Предыдущий", "next": "Следующий"}


def parse_command(key: str, payload: bytes) -> dict | None:
    if len(payload) > 48:
        return None
    try:
        value = payload.decode()
    except UnicodeError:
        return None
    if key in BUTTONS and value == "PRESS":
        return {"action": key}
    if key == "muted" and value in ("ON", "OFF"):
        return {"action": "mute", "value": value == "ON"}
    if key == "volume" and re.fullmatch(r"(?:[0-9]{1,2}|100)(?:\.0+)?", value):
        return {"action": "volume", "value": int(float(value))}
    if key == "mode" and value in MODES:
        return {"action": "source", "value": MODES[value]}
    return None


def discovery(node: str, control: bool) -> dict:
    root = f"vega/{node}"
    device = {"identifiers": [f"vega_{node}"], "name": f"Vega {node}", "model": "SU-109"}
    configs = {}

    def add(kind, key, label, writable=False, **extra):
        topic = f"homeassistant/{kind}/vega_{node}/{key}/config"
        config = {"name": label, "unique_id": f"vega_{node}_{key}", "device": device,
                  "availability_topic": root+"/availability", **extra}
        if kind != "button":
            config.update(state_topic=root+"/state", value_template="{{ value_json." + key + " }}")
        if writable:
            config.update(command_topic=root+"/set/"+key, retain=False)
        # Clear retained controls when a bridge switches back to read-only.
        configs[topic] = "" if writable and not control else json.dumps(config, ensure_ascii=False)

    add("sensor", "title", "Композиция")
    add("sensor", "artist", "Исполнитель")
    add("sensor", "input", "Активный вход")
    add("sensor", "codec", "Формат")
    add("sensor", "level", "Уровень громкости", unit_of_measurement="%")
    add("binary_sensor", "playing", "Воспроизведение")
    add("binary_sensor", "output", "USB-ЦАП")
    add("binary_sensor", "silent", "Звук выключен")
    add("number", "volume", "Громкость", True, min=0, max=100, step=1, mode="slider", unit_of_measurement="%")
    add("select", "mode", "Выбор входа", True, options=list(MODES))
    add("switch", "muted", "Без звука", True)
    for name, label in BUTTONS.items():
        add("button", name, label, True)
    return configs


def public_state(data: dict) -> dict:
    modes = {v: k for k, v in MODES.items()}
    active = data.get("input") or data["source"]
    result = {k: str(data.get(k) or "")[:200] for k in ("title", "artist", "codec")}
    result["input"] = {"nextcloud": "Nextcloud", "usb": "USB", "smb": "SMB",
                       "none": "Нет"}.get(active, modes.get(active, "Эфир"))
    result["mode"] = modes.get(data.get("mode"), "Авто")
    result["level"] = result["volume"] = data["volume"]
    for k in ("muted", "playing", "output"):
        result[k] = "ON" if data[k] else "OFF"
    result["silent"] = result["muted"]
    return result


class Bridge:
    def __init__(self, client, args, controller):
        self.client, self.controller = client, controller
        self.root = "vega/" + args.node
        self.configs = discovery(args.node, args.control)
        self.control = args.control
        self.ready = threading.Event()
        self.refresh = threading.Event()
        self.actions = queue.Queue(maxsize=8)
        self.generation = 0
        self.online = False

    def connected(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            logging.warning("Брокер отклонил подключение (%s)", reason)
            return
        from paho.mqtt.subscribeoptions import SubscribeOptions
        self.generation += 1
        self.online = False
        client.publish(self.root+"/availability", "offline", qos=1, retain=True)
        client.subscribe("homeassistant/status")
        if self.control:
            # MQTT 5: don't replay stored commands, keep the retained flag on new ones.
            client.subscribe(self.root+"/set/+", options=SubscribeOptions(
                qos=0, retainHandling=2, retainAsPublished=True))
        self.refresh.set()
        self.ready.set()

    def disconnected(self, *args):
        self.ready.clear()
        self.online = False

    def message(self, client, userdata, msg):
        if msg.topic == "homeassistant/status" and msg.payload == b"online":
            self.refresh.set()
            return
        prefix = self.root+"/set/"
        if not (self.control and self.online and msg.topic.startswith(prefix)) or msg.retain:
            return
        action = parse_command(msg.topic[len(prefix):], msg.payload)
        if action:
            try:
                self.actions.put_nowait((self.generation, time.monotonic(), action))
            except queue.Full:
                logging.warning("Пропущена команда при перегрузке MQTT")

    def serve(self):
        due = heartbeat = 0.
        previous = None
        while True:
            if not self.ready.wait(.5):
                continue
            if self.refresh.is_set():
                self.refresh.clear()
                for topic, body in self.configs.items():
                    self.client.publish(topic, body, qos=1, retain=True)
                due = heartbeat = 0.
            action = None
            if time.monotonic() < due:
                try:
                    generation, stamp, action = self.actions.get(timeout=min(.5,max(0.,due-time.monotonic())))
                except queue.Empty:
                    continue
                if generation != self.generation or not self.online or time.monotonic()-stamp > 2:
                    continue
            try:
                state = public_state(self.controller.state(action))
            except (OSError, ValueError, KeyError) as exc:
                logging.warning("Нет ответа Vega (%s)", type(exc).__name__)
                self.online = False
                self.client.publish(self.root+"/availability", "offline", qos=1, retain=True)
                due = time.monotonic() + 3
                continue
            if state != previous or time.monotonic() >= heartbeat or not self.online:
                # The last song and artist are not retained at the broker.
                self.client.publish(self.root+"/state", json.dumps(state, ensure_ascii=False))
                previous, heartbeat = state, time.monotonic()+15
            if not self.online:
                self.client.publish(self.root+"/availability", "online", qos=1, retain=True)
                self.online = True
            due = time.monotonic() + 3


def options(argv=None):
    parser = argparse.ArgumentParser(description="Vega → Home Assistant по MQTT 5")
    parser.add_argument("--node", required=True, help="уникальное имя проигрывателя, например livingroom")
    parser.add_argument("--broker", default="127.0.0.1")
    parser.add_argument("--mqtt-port", type=int)
    parser.add_argument("--port", type=int, default=8080, help="порт локальной Vega")
    parser.add_argument("--ca", help="файл домашнего CA для TLS")
    parser.add_argument("--control", action="store_true", help="разрешить команды")
    parser.add_argument("--remove", action="store_true", help="удалить MQTT discovery этого проигрывателя")
    args = parser.parse_args(argv)
    if not re.fullmatch("[a-z0-9_-]{1,32}", args.node):
        parser.error("Неверное имя проигрывателя")
    args.tls = bool(args.ca) or args.broker not in ("127.0.0.1", "::1")
    if args.mqtt_port is None:
        args.mqtt_port = 8883 if args.tls else 1883
    if not 1 <= args.port <= 65535 or not 1 <= args.mqtt_port <= 65535:
        parser.error("Порт должен быть от 1 до 65535")
    return args


def main():
    args = options()
    import paho.mqtt.client as mqtt
    from vega_local import Controller
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="vega-"+args.node+("-cleanup" if args.remove else ""),
                         protocol=mqtt.MQTTv5)
    bridge = Bridge(client, args, None if args.remove else Controller(args.port))
    if args.tls:
        client.tls_set(ca_certs=args.ca)
    username = os.environ.get("VEGA_MQTT_USER")
    password = os.environ.get("VEGA_MQTT_PASSWORD")
    if os.environ.get("VEGA_MQTT_PASSWORD_FILE"):
        from pathlib import Path
        password = Path(os.environ["VEGA_MQTT_PASSWORD_FILE"]).read_text("utf8").rstrip("\r\n")
    if username:
        client.username_pw_set(username, password)
    elif password:
        raise SystemExit("Укажите VEGA_MQTT_USER")
    availability = bridge.root+"/availability"
    client.will_set(availability, "offline", qos=1, retain=True)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.max_queued_messages_set(64)
    client.on_connect = bridge.connected
    client.on_disconnect = bridge.disconnected
    client.on_message = bridge.message
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    client.connect_async(args.broker, args.mqtt_port, keepalive=20)
    client.loop_start()
    try:
        if not args.remove:
            bridge.serve()
        elif not bridge.ready.wait(15):
            raise SystemExit("Брокер недоступен")
        else:
            for topic in (*bridge.configs, availability):
                sent = client.publish(topic, b"", qos=1, retain=True)
                sent.wait_for_publish(3)
                if not sent.is_published():
                    raise SystemExit("Брокер не подтвердил удаление")
    except KeyboardInterrupt:
        pass
    finally:
        if not args.remove and client.is_connected():
            client.publish(availability, "offline", qos=1, retain=True).wait_for_publish(2)
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
