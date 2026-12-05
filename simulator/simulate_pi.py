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
--env-scenario picks what the air does (levels follow the thresholds set on the dashboard, read from
--backend; defaults 35/40 C and 70/80 %RH if it can't be reached):
  normal  about 25 C and 60 %RH with slow drift (no flags)
  humid   humidity climbs: condensation risk, high humidity warning, then alarm; drops back to between the
          warning and alarm levels (alarm event closes, warning event opens), then back to normal
  hot     temperature climbs: rapid rise, high temperature warning, then alarm; then falls back to normal
  fault   nulls, out-of-range values, a one-sample spike, skipped messages, a duplicate and a non-JSON
          message: all rejected or ignored, no temperature or humidity flag; "Sensor offline" fires once (no valid reading for over 60 s); then normal
  off     sends no temperature/humidity at all (dashboard shows "No data" and "Sensor offline")
--no-meter sends only temperature/humidity (to test the environment while the real Pi reads the meter;
then run the Pi with  meter_agent.py --no-env  so only one source sends temperature/humidity).
"""
import argparse
import json
import math
import random
import threading
import urllib.request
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


def env_limits(backend, meter):
    """Thresholds currently set on the dashboard, so the scenarios cross them whatever they are."""
    L = {"temp_warn_c": 35.0, "temp_alarm_c": 40.0, "rh_warn": 70.0, "rh_alarm": 80.0}
    try:
        with urllib.request.urlopen(f"{backend}/api/env/{meter}?limit=1", timeout=3) as r:
            L.update({k: float(v) for k, v in json.load(r)["limits"].items() if k in L})
        print(f"[env] thresholds from the dashboard: {L}", flush=True)
    except Exception:
        print(f"[env] backend not reachable, default thresholds: {L}", flush=True)
    return L


def ramp(a, b, step):
    """a, a+step, ..., b (inclusive), rounded to 0.1"""
    out, v, step = [], a, (abs(step) if b >= a else -abs(step))
    while (step > 0 and v < b) or (step < 0 and v > b):
        out.append(round(v, 1))
        v += step
    return out + [round(b, 1)]


def normal_values():
    """About 25 C and 60 %RH with slow drift, forever."""
    start = time.time()
    while True:
        e = time.time() - start
        yield {"temp_c": round(25.0 + 0.4 * math.sin(e / 600.0) + random.uniform(-0.1, 0.1), 1),
               "rh": round(60.0 + 3.0 * math.sin(e / 900.0) + random.uniform(-0.3, 0.3), 1)}


def scenario_steps(scenario, L):
    """Messages for one scenario: a dict, None (skip one interval), "DUPLICATE" or "NOT_JSON"."""
    if scenario == "hot":
        top = L["temp_alarm_c"] + 1.5
        temps = [25.0] * 3 + ramp(25.0, top, 1.0) + [top] * 3 + ramp(top, 25.0, 1.5) + [25.0] * 3
        return [{"temp_c": t, "rh": 60.0} for t in temps]
    if scenario == "humid":
        top = min(L["rh_alarm"] + 4, 99.0)
        mid = round((L["rh_warn"] + L["rh_alarm"]) / 2, 1)
        if L["rh_alarm"] - mid < 2.5:            # stay clear of the 2 %RH hysteresis band
            mid = round(L["rh_alarm"] - 2.5, 1)
        rhs = [60.0] * 3 + ramp(60, top, 2.0) + [top] * 3 + ramp(top, mid, 2.0) + [mid] * 5 + ramp(mid, 60, 3.0) + [60.0] * 3
        return [{"temp_c": 26.0, "rh": h} for h in rhs]
    if scenario == "fault":
        v = lambda t=25.0, h=60.0: {"temp_c": t, "rh": h}
        return [v(), v(25.1, 60.2), {"temp_c": None, "rh": 60.0}, v(25.1, 60.1), {"temp_c": 150.0, "rh": 60.0},
                {"temp_c": 25.0, "rh": 120.0}, v(25.2, 60.0), v(37.5, 60.0), v(25.2, 60.1), None, None,
                {"temp_c": "abc", "rh": 60.0}, {"temp_c": 25.1}, "DUPLICATE", "NOT_JSON", v(25.1, 60.0)]
    return []


def env_loop(client, args):
    topic = f"ntu/iot/lab/{args.meter}/env"
    print(f"[env] publishing to {topic} every {args.env_interval}s (scenario: {args.env_scenario})", flush=True)
    if args.env_scenario == "off":
        print("[env] scenario off: sending no temperature/humidity", flush=True)
        return
    steps = scenario_steps(args.env_scenario, env_limits(args.backend, args.meter))
    normal = normal_values()
    seq, last = 0, None
    for i in range(10 ** 9):
        started = time.time()
        if i < len(steps):
            m = steps[i]
            if i == len(steps) - 1:
                print(f"[env] scenario '{args.env_scenario}' done, back to normal", flush=True)
        else:
            m = next(normal)
        if m is None:
            print("[env] (skipped one message)", flush=True)
        elif m == "DUPLICATE":
            client.publish(topic, last, qos=1)
            print("[env] sent the previous message again (duplicate)", flush=True)
        elif m == "NOT_JSON":
            client.publish(topic, "this is not json", qos=1)
            print("[env] sent a non-JSON message", flush=True)
        else:
            seq += 1
            msg = {"meter_id": args.meter, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   **m, "sensor": "simulated", "seq": seq}
            t, h = m.get("temp_c"), m.get("rh")
            if isinstance(t, (int, float)) and isinstance(h, (int, float)) and h > 0:
                msg["dew_point_c"] = round(dew_point(t, h), 1)
            last = json.dumps(msg)
            client.publish(topic, last, qos=1)
            print(f"[env] #{seq} {t} C {h} %RH", flush=True)
        time.sleep(max(0.0, args.env_interval - (time.time() - started)))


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
    ap.add_argument("--env-scenario", default="normal", choices=["normal", "humid", "hot", "fault", "off"])
    ap.add_argument("--backend", default="http://localhost:3000", help="to read the dashboard thresholds")
    ap.add_argument("--no-meter", action="store_true",
                    help="send only temperature/humidity (the real Pi reads the meter)")
    args = ap.parse_args()

    topic = f"ntu/iot/lab/{args.meter}/reading"
    meter = DigitalMeter(args.start_kwh)
    # start the simulated clock at the current wall-clock time of day
    sim_time = (time.time() % 86400) + 8 * 3600  # SGT offset for the load profile

    # With --no-meter the real Pi owns the meter's online/offline status and its client id, so leave both alone
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"sim-env-{args.meter}" if args.no_meter else f"edge-{args.meter}")
    if not args.no_meter:
        client.will_set(f"ntu/iot/lab/{args.meter}/status", "offline", qos=1, retain=True)
    client.connect(args.host, args.port, keepalive=30)
    client.loop_start()
    if not args.no_meter:
        client.publish(f"ntu/iot/lab/{args.meter}/status", "online", qos=1, retain=True)

    def stop(*_):
        if not args.no_meter:
            client.publish(f"ntu/iot/lab/{args.meter}/status", "offline", qos=1, retain=True).wait_for_publish(2)
        client.loop_stop()
        client.disconnect()
        sys.exit(0)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    if args.env_interval > 0:
        threading.Thread(target=env_loop, args=(client, args), daemon=True).start()

    if args.no_meter:
        print("[edge] --no-meter: not sending meter readings", flush=True)
        while True:
            time.sleep(3600)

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
