#!/usr/bin/env python3
"""
Edge simulator for the Raspberry Pi node.

Stands in for: camera capture -> 7-segment ROI crop -> digit OCR -> MQTT publish.
It models a cumulative kWh register on a 6-digit, 1-decimal 7-segment LCD and a
lab load profile, then publishes what the OCR "read" plus a confidence score.
Occasionally it injects realistic OCR faults (segment confusion such as 8<->0,
1<->7, 5<->6, or a dropped digit) so the backend's validation can be exercised.

Payload (JSON) to  ntu/iot/lab/<METER_ID>/reading :
  {meter_id, ts, raw_text, kwh, confidence, display_type, fw, seq}

It also stands in for the AM2302/DHT22 sensor (turn off with --env-interval 0):
Payload (JSON) to  ntu/iot/lab/<METER_ID>/env  every --env-interval seconds:
  {meter_id, ts, temp_c, rh, dew_point_c, sensor, seq}
--env-scenario picks what the air does:
  normal  about 25 C and 60 %RH with slow drift (no flags)
  humid   humidity climbs to about 95 %RH over 5 minutes: high humidity, then condensation risk
  hot     temperature climbs to about 42 C over 5 minutes: rapid rise, then high temperature
"""
import argparse
import math
import threading
import json
import math
import random
import signal
import sys
import time
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

# Segment-level confusions a real 7-seg OCR typically makes (one segment off).
CONFUSIONS = {"8": "0", "0": "8", "1": "7", "7": "1", "5": "6", "6": "5", "3": "9", "9": "3"}


class DigitalMeter:
    """Cumulative energy register shown on a 7-segment display."""

    def __init__(self, start_kwh: float, digits: int = 6, decimals: int = 1):
        self.kwh = start_kwh
        self.digits = digits
        self.decimals = decimals

    def load_watts(self, sim_time: float) -> float:
        """Lab load: base equipment + daytime bench usage + random spikes."""
        hour = (sim_time / 3600.0) % 24
        base = 350.0  # PCs, routers, fridge
        day = 1400.0 * max(0.0, math.sin(math.pi * (hour - 8) / 11)) if 8 <= hour <= 19 else 0.0
        spike = random.choice([0, 0, 0, 0, 0, 900, 1800])  # soldering station / oscilloscopes / heater
        return max(0.0, random.gauss(base + day + spike, 60))

    def advance(self, sim_dt: float, sim_time: float) -> float:
        p = self.load_watts(sim_time)
        self.kwh += p * sim_dt / 3_600_000.0
        return p

    def display_text(self) -> str:
        """What the LCD physically shows, e.g. '01234.5' (register truncates, not rounds)."""
        scale = 10 ** self.decimals
        shown = math.floor(self.kwh * scale) / scale
        int_digits = self.digits - self.decimals
        return f"{shown:0{int_digits + self.decimals + 1}.{self.decimals}f}"


def ocr_read(true_text: str, fault_rate: float):
    """Simulate the OCR stage: returns (text, confidence)."""
    if random.random() >= fault_rate:
        return true_text, round(random.uniform(0.90, 0.995), 3)
    chars = list(true_text)
    idxs = [i for i, c in enumerate(chars) if c in CONFUSIONS]
    if random.random() < 0.25:
        # most-significant non-zero digit lost to glare on the left of the display
        lead = next(i for i, c in enumerate(chars) if c not in "0.")
        del chars[lead]
        return "".join(chars), round(random.uniform(0.45, 0.70), 3)
    if idxs:
        i = random.choice(idxs[:-2] or idxs)  # bias toward high-order digits (the bad case)
        chars[i] = CONFUSIONS[chars[i]]
    return "".join(chars), round(random.uniform(0.50, 0.82), 3)


def dew_point(temp_c, rh):
    """Magnus formula, Alduchov & Eskridge (1996) coefficients: same as edge/env_sensor.py and the backend."""
    a, b = 17.625, 243.04
    g = math.log(max(rh, 0.1) / 100.0) + a * temp_c / (b + temp_c)
    return b * g / (a - g)


def env_values(scenario, elapsed_s):
    """Temperature (C) and humidity (%RH) for this scenario, elapsed_s seconds after start."""
    ramp = min(1.0, elapsed_s / 300.0)                       # 0 -> 1 over 5 minutes
    t = 25.0 + 0.4 * math.sin(elapsed_s / 600.0) + random.uniform(-0.1, 0.1)
    h = 60.0 + 3.0 * math.sin(elapsed_s / 900.0) + random.uniform(-0.3, 0.3)
    if scenario == "humid":
        h += 35.0 * ramp
    elif scenario == "hot":
        t += 17.0 * ramp
    return round(t, 1), round(min(h, 99.9), 1)


def env_loop(client, args):
    topic = f"ntu/iot/lab/{args.meter}/env"
    seq, start = 0, time.time()
    print(f"[env] publishing to {topic} every {args.env_interval}s (scenario: {args.env_scenario})", flush=True)
    while True:
        t, h = env_values(args.env_scenario, time.time() - start)
        seq += 1
        msg = {"meter_id": args.meter, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
               "temp_c": t, "rh": h, "dew_point_c": round(dew_point(t, h), 1), "sensor": "simulated", "seq": seq}
        client.publish(topic, json.dumps(msg), qos=1)
        print(f"[env] #{seq} {t} C {h} %RH", flush=True)
        time.sleep(args.env_interval)


def main():
    ap = argparse.ArgumentParser(description="Raspberry Pi digital-meter edge simulator")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--meter", default="MTR-01")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between publishes")
    ap.add_argument("--time-scale", type=float, default=60.0,
                    help="simulated seconds per real second (60 => each 5 s tick = 5 min of load)")
    ap.add_argument("--start-kwh", type=float, default=1234.5)
    ap.add_argument("--fault-rate", type=float, default=0.04, help="probability of an OCR misread")
    ap.add_argument("--env-interval", type=float, default=10.0,
                    help="seconds between temperature/humidity messages (0 = don't send any)")
    ap.add_argument("--env-scenario", default="normal", choices=["normal", "humid", "hot"])
    args = ap.parse_args()

    topic = f"ntu/iot/lab/{args.meter}/reading"
    meter = DigitalMeter(args.start_kwh)
    # start the simulated clock at the current wall-clock time of day
    sim_time = (time.time() % 86400) + 8 * 3600  # SGT offset for the load profile

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"edge-{args.meter}")
    client.will_set(f"ntu/iot/lab/{args.meter}/status", "offline", qos=1, retain=True)
    client.connect(args.host, args.port, keepalive=30)
    client.loop_start()
    client.publish(f"ntu/iot/lab/{args.meter}/status", "online", qos=1, retain=True)

    def stop(*_):
        client.publish(f"ntu/iot/lab/{args.meter}/status", "offline", qos=1, retain=True).wait_for_publish(2)
        client.loop_stop()
        client.disconnect()
        sys.exit(0)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    if args.env_interval > 0:
        threading.Thread(target=env_loop, args=(client, args), daemon=True).start()

    seq = 0
    print(f"[edge] publishing to {topic} every {args.interval}s (time-scale x{args.time_scale})", flush=True)
    while True:
        sim_dt = args.interval * args.time_scale
        sim_time += sim_dt
        watts = meter.advance(sim_dt, sim_time)
        true_text = meter.display_text()
        text, conf = ocr_read(true_text, args.fault_rate)
        try:
            kwh = float(text)
        except ValueError:
            kwh = None
        seq += 1
        payload = {
            "meter_id": args.meter,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "raw_text": text,
            "kwh": kwh,
            "confidence": conf,
            "display_type": "7SEG_LCD",
            "fw": "edge-sim-1.0",
            "seq": seq,
        }
        client.publish(topic, json.dumps(payload), qos=1)
        flag = "" if text == true_text else f"  <-- OCR FAULT (true {true_text})"
        print(f"[edge] #{seq} {text} kWh conf={conf} load~{watts:.0f}W{flag}", flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
