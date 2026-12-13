#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bemfa_bridge.py - expose the sterilizer to Mi Home through Bemfa (MQTT).

Mi Home cannot accept a DIY device directly (no personal developer channel), but
it can bind a third-party platform account. This script is the missing half:

    Mi Home / XiaoAI --cloud--> Bemfa MQTT --> this bridge --> BLE (DB 02 04)

Setup:
  1. cloud.bemfa.com -> console: copy the private key and create a topic whose
     name ends in 006 (switch), e.g. "shajun006". A 004 topic (sensor) is optional.
  2. Mi Home -> 我的 -> 其他平台设备 -> 添加 -> 巴法 -> log in with the Bemfa
     account; the virtual switch appears (and can be tested before any hardware).
  3. pip install "paho-mqtt>=2" "bleak>=3,<4"
  4. BEMFA_KEY=<private key> python tools/bemfa_bridge.py --topic shajun006
     (add --address <MAC> if the name scan is unreliable)

The BLE device is connected on demand: each command costs one scan + connect
(~5-15 s), because the holder stops advertising while a link is up. Only one
host can hold it, so close the web page before running this.

Exit codes: 0 ok, 2 device not found, 3 write failed, 4 configuration error.
"""

import argparse
import asyncio
import json
import os
import sys
import time


def _paho():
    try:
        from paho.mqtt import client as mqtt
    except ImportError:
        raise SystemExit('paho-mqtt is required: pip install "paho-mqtt>=2"')
    return mqtt


def bx():
    """Import the BLE helpers on demand (keeps --help working without bleak)."""
    import blectx
    return blectx


START = bytes.fromhex("DB020401")   # DB 02 04 01 = start sterilizing now
STOP = bytes.fromhex("DB020400")    # DB 02 04 00 = stop


def command_frame(on: bool) -> bytes:
    return START if on else STOP


def parse_payload(payload) -> bool | None:
    """Accept both the legacy 'on'/'off' strings and the JSON device messages.

    Mi Home's third-party sync (001-009) speaks the string form; the newer
    categories (010-024, e.g. 013 air purifier) use JSON such as {"on": true}.
    """
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    value = str(payload).strip()
    low = value.lower()
    if low == "on":
        return True
    if low == "off":
        return False
    if value.startswith("{"):
        try:
            obj = json.loads(value)
        except ValueError:
            return None
        if isinstance(obj, dict) and isinstance(obj.get("on"), bool):
            return obj["on"]
    return None


def status_frame() -> bytes:
    return bytes.fromhex("DB0402" + f"{int(time.time()):08X}")


def parse_status(frame: bytes):
    """Decode a BD0B02 / BD0E02 state reply; returns None if it is not one."""
    s = bytes(frame).hex().upper()
    if s[:6] not in ("BD0B02", "BD0E02", "BD1102", "BD0002", "BD0202"):
        return None
    out = {"running": s[6:8] == "01"}
    if len(s) >= 18:
        try:
            out["battery"] = int(s[16:18], 16)
        except ValueError:
            pass
    if len(s) >= 16:
        total, elapsed = int(s[8:12], 16), int(s[12:16], 16)
        out["remaining_s"] = max(0, total - elapsed)
        out["total_s"] = total
    return out


class Device:
    """On-demand BLE access to the holder."""

    def __init__(self, a):
        self.address = a.address
        self.name = a.name
        self.scan_time = a.scan_time
        self.timeout = a.connect_timeout
        self.dry_run = a.dry_run
        self.verbose = a.verbose

    def log(self, msg):
        print(msg, flush=True)

    async def _connect(self):
        if self.dry_run:
            return None
        return await bx().connect(self.name, self.address, self.scan_time,
                                  self.timeout,
                                  on_disconnect=lambda _: self.log("[!] device disconnected"))

    async def set_running(self, on: bool) -> bool:
        frame = command_frame(on)
        if self.dry_run:
            self.log(f"[dry-run] would send {frame.hex(' ').upper()}")
            return True
        client = await self._connect()
        if client is None:
            return False
        try:
            ch = bx().find_char(client, "1001")
            if ch is None:
                self.log("[x] characteristic 1001 not found")
                return False
            await client.write_gatt_char(ch, frame, response=False)
            self.log(f"[TX] {frame.hex(' ').upper()}  ({'start' if on else 'stop'})")
            await asyncio.sleep(0.5)   # let the device act before disconnecting
            return True
        except Exception as e:
            self.log(f"[!] write failed: {type(e).__name__}: {e}")
            return False
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    async def read_state(self):
        """Connect, ask for state twice (the first frame often gets no reply)."""
        if self.dry_run:
            self.log("[dry-run] would query state")
            return {"running": False, "battery": 100}
        client = await self._connect()
        if client is None:
            return None
        got = []

        def on_notify(_ch, data):
            got.append(bytes(data))

        try:
            for c in bx().notifiable(client):
                try:
                    await client.start_notify(c, on_notify)
                except Exception:
                    pass
            ch = bx().find_char(client, "1001")
            if ch is None:
                return None
            await client.write_gatt_char(ch, status_frame(), response=False)
            await asyncio.sleep(1.0)
            await client.write_gatt_char(ch, status_frame(), response=False)
            await asyncio.sleep(1.5)
            for frame in reversed(got):
                parsed = parse_status(frame)
                if parsed:
                    return parsed
            return None
        except Exception as e:
            self.log(f"[!] state query failed: {type(e).__name__}: {e}")
            return None
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass


class Bridge:
    def __init__(self, a, device: Device):
        self.a = a
        self.device = device
        self.lock = asyncio.Lock()

    def log(self, msg):
        print(msg, flush=True)

    async def apply(self, payload) -> bool | None:
        on = parse_payload(payload)
        if on is None:
            self.log(f"[!] ignoring payload {payload!r} (expected on/off)")
            return None
        async with self.lock:
            ok = await self.device.set_running(on)
        if not ok:
            self.log("[x] command not delivered; Mi Home state may be stale")
            return None
        if self.a.sensor_topic:
            # The sensor model wants "#temperature#humidity#switch#"; only the
            # switch field is meaningful here, the other two stay empty.
            state = "on" if on else "off"
            self.a.publish(self.a.sensor_topic + "/up", f"##{state}")
            self.log(f"[TX] sensor {state}")
        return on


def build_parser():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--key", default=os.environ.get("BEMFA_KEY", ""),
                    help="Bemfa private key / MQTT client id (or BEMFA_KEY)")
    ap.add_argument("--host", default=os.environ.get("BEMFA_HOST", "bemfa.com"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("BEMFA_PORT", "9501")),
                    help="9501 plain, 9503 TLS")
    ap.add_argument("--topic", required=False,
                    help="switch topic, e.g. shajun006 (ends in 006)")
    ap.add_argument("--sensor-topic", default="",
                    help="optional 004 sensor topic for state feedback")
    ap.add_argument("-a", "--address", default=None, help="pin the device MAC")
    ap.add_argument("-n", "--name", default=None,
                    help="advertising name prefix (default: blectx default set)")
    ap.add_argument("--scan-time", type=float, default=8.0)
    ap.add_argument("--connect-timeout", type=float, default=25.0)
    ap.add_argument("--poll", type=float, default=0,
                    help="seconds between state polls (0 = only after commands)")
    ap.add_argument("--dry-run", action="store_true",
                    help="log commands without touching BLE (Mi Home side still works)")
    ap.add_argument("--once", choices=["on", "off"],
                    help="send one BLE command and exit (no MQTT)")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap


async def run_async(a) -> int:
    if a.name is None:
        a.name = bx().DEFAULT_NAME_SPEC
    device = Device(a)

    if a.once:
        ok = await device.set_running(a.once == "on")
        return 0 if ok else 3

    if not a.key or not a.topic:
        print("[x] --key (or BEMFA_KEY) and --topic are required for MQTT mode")
        return 4

    mqtt = _paho()
    loop = asyncio.get_running_loop()

    if hasattr(mqtt, "CallbackAPIVersion"):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=a.key)
    else:
        client = mqtt.Client(client_id=a.key)
    a.publish = client.publish
    bridge = Bridge(a, device)

    def on_connect(_client, _userdata, _flags, rc, *_):
        code = getattr(rc, "value", rc)
        if code == 0:
            client.subscribe(a.topic, qos=1)
            print(f"[+] MQTT connected to {a.host}:{a.port}, subscribed {a.topic}",
                  flush=True)
        else:
            print(f"[!] MQTT connect failed: {rc}", flush=True)

    def on_message(_client, _userdata, msg):
        payload = msg.payload.decode("utf-8", "replace")
        print(f"[RX] {msg.topic} <- {payload}", flush=True)
        asyncio.run_coroutine_threadsafe(bridge.apply(payload), loop)

    client.on_connect = on_connect
    client.on_message = on_message
    try:
        client.connect(a.host, a.port, keepalive=60)
    except Exception as e:
        print(f"[x] cannot reach {a.host}:{a.port}: {e}")
        return 2
    client.loop_start()

    async def poll_loop():
        while True:
            await asyncio.sleep(a.poll)
            async with bridge.lock:
                state = await device.read_state()
            if state:
                value = "on" if state.get("running") else "off"
                client.publish(a.topic + "/up", value)
                if a.sensor_topic:
                    client.publish(a.sensor_topic + "/up", f"##{value}")
                print(f"[state] {value}  battery={state.get('battery')}", flush=True)

    task = asyncio.create_task(poll_loop()) if a.poll > 0 else None
    print("[*] waiting for Mi Home commands (Ctrl-C to stop)", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        if task:
            task.cancel()
        client.loop_stop()
        client.disconnect()
    return 0


def main():
    a = build_parser().parse_args()
    try:
        return asyncio.run(run_async(a))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
