#!/usr/bin/env python3
"""
meter_agent.py - the real edge program: camera -> OCR -> MQTT.
Replaces simulate_pi.py. Sends the SAME JSON message, so the backend and dashboard don't change.

  python3 meter_agent.py --host localhost

Every --interval seconds it:
  1. grabs --frames photos in quick succession (default 5)
  2. reads each one with the OCR
  3. publishes the reading only if at least --min-votes photos agree (default 3)
     and each of them is confident enough (default 0.8)
Otherwise it skips that round and prints why.

The digit boxes FOLLOW the display (tracker.py): every photo is first checked with the
current boxes (~10 ms); if the display has moved, tilted or changed distance, the boxes are
re-fitted around the digits (~0.1 s), and only after a big move is the whole photo searched.
calibration.json is just the starting point, and is updated whenever the boxes move.

Temperature and humidity (AM2302/DHT22, env_sensor.py) are read in the background every
--env-interval seconds and published on a separate topic, ntu/iot/lab/<meter>/env, so they keep
flowing even when a meter reading is skipped. If the sensor isn't connected, the meter readings
carry on as before.
"""
import argparse
import json
import signal
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone

import cv2
import paho.mqtt.client as mqtt

import os

import sevenseg
from env_sensor import EnvSensor
from tracker import Tracker
from camera import open_camera, grab

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="localhost", help="MQTT broker (the Pi itself if Mosquitto runs here)")
ap.add_argument("--port", type=int, default=1883)
ap.add_argument("--meter", default="MTR-01")
ap.add_argument("--display-type", default="7SEG_LCD", choices=["7SEG_LCD", "7SEG_LED"])
ap.add_argument("--interval", type=float, default=5.0, help="seconds between readings")
ap.add_argument("--frames", type=int, default=5, help="photos per reading")
ap.add_argument("--min-votes", type=int, default=3, help="photos that must agree")
ap.add_argument("--min-conf", type=float, default=0.8, help="confidence needed per photo")
ap.add_argument("--exposure", type=int, default=None, help="fixed exposure in microseconds")
ap.add_argument("--digits", type=int, default=6, help="digits on the display (if there is no calibration.json)")
ap.add_argument("--decimals", type=int, default=1, help="digits after the decimal point (same)")
ap.add_argument("--no-tracking", action="store_true",
                help="keep the boxes fixed where calibration.json put them (old behaviour)")
ap.add_argument("--env-interval", type=float, default=10.0, help="seconds between temperature/humidity readings")
ap.add_argument("--no-env", action="store_true", help="don't read the temperature/humidity sensor")
args = ap.parse_args()

calib = sevenseg.load_calibration() if os.path.exists("calibration.json") else None
if calib is None:
    print("[edge] no calibration.json: the digits will be found automatically in the first photo", flush=True)
if calib is None and args.no_tracking:
    sys.exit("--no-tracking needs calibration.json: run  python3 calibrate.py  first")
tracker = Tracker(calib, args.digits, args.decimals)
topic = f"ntu/iot/lab/{args.meter}/reading"
status_topic = f"ntu/iot/lab/{args.meter}/status"
env_topic = f"ntu/iot/lab/{args.meter}/env"

# --- MQTT (same setup as the simulator) ---
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"edge-{args.meter}")
client.will_set(status_topic, "offline", qos=1, retain=True)   # broker announces this if we vanish
client.connect(args.host, args.port, keepalive=30)
client.loop_start()
client.publish(status_topic, "online", qos=1, retain=True)

# --- Temperature / humidity in a background thread (the sensor is slow; the camera must not wait) ---
def env_loop(sensor):
    seq = 0
    while True:
        started = time.time()
        r = sensor.read()
        if r is not None:
            seq += 1
            msg = {"meter_id": args.meter, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   **r, "sensor": "AM2302", "seq": seq}
            client.publish(env_topic, json.dumps(msg), qos=1)
            print(f"[env] {r['temp_c']} C  {r['rh']} %RH  dew point {r['dew_point_c']} C", flush=True)
        else:
            print("[env] no reading this time (sensor missed it)", flush=True)
        time.sleep(max(2.0, args.env_interval - (time.time() - started)))   # AM2302: at most one read per 2 s


if not args.no_env:
    env = EnvSensor()
    if env.found:
        threading.Thread(target=env_loop, args=(env,), daemon=True).start()
        print(f"[env] temperature/humidity every {args.env_interval:.0f}s on {env_topic}", flush=True)
    else:
        print("[env] sensor driver not found: carrying on without temperature/humidity "
              "(see env_test.py)", flush=True)

cam = open_camera(exposure_us=args.exposure)
print(f"[edge] camera ready, publishing to {topic} every {args.interval}s", flush=True)


def stop(*_):
    if tracker.changed:
        tracker.save()
    client.publish(status_topic, "offline", qos=1, retain=True).wait_for_publish(2)
    client.loop_stop()
    client.disconnect()
    cam.stop()
    sys.exit(0)


signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)

seq = 0
last_save = 0.0
while True:
    started = time.time()

    # 1-2. Burst of photos, each read by the OCR
    results = []
    for _ in range(args.frames):
        frame = grab(cam)
        if args.no_tracking:
            results.append(sevenseg.read_display(frame, tracker.calib))
            results[-1]["how"] = "fixed"
        else:
            results.append(tracker.read(frame))
        time.sleep(0.15)
    moved = [r["how"] for r in results if r["how"] in ("track", "search")]
    if tracker.changed and time.time() - last_save > 30:      # keep calibration.json up to date
        tracker.save()
        last_save = time.time()

    # 3. Vote: only confident, valid readings count
    good = [r for r in results if r["value"] is not None and r["confidence"] >= args.min_conf]
    votes = Counter(r["text"] for r in good)
    seen = " ".join(f"{r['text']}({r['confidence']:.2f})" for r in results)

    if votes and votes.most_common(1)[0][1] >= args.min_votes:
        text, n = votes.most_common(1)[0]
        agreeing = [r for r in good if r["text"] == text]
        seq += 1
        payload = {
            "meter_id": args.meter,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "raw_text": text,
            "kwh": agreeing[0]["value"],
            "confidence": round(sum(r["confidence"] for r in agreeing) / n, 3),
            "display_type": args.display_type,
            "fw": "edge-ocr-1.1",
            "seq": seq,
            "votes": f"{n}/{args.frames}",
            "roi": [[round(x), round(y)] for x, y in tracker.calib["quad"]],   # where the digits were found
        }
        client.publish(topic, json.dumps(payload), qos=1)
        cv2.imwrite("latest_snapshot.jpg", agreeing[0]["flat"])   # what was read, for checking
        note = f"  (boxes moved: {', '.join(moved)})" if moved else ""
        print(f"[edge] #{seq} {text} kWh  votes {n}/{args.frames}  conf {payload['confidence']}{note}", flush=True)
    else:
        print(f"[edge] skipped (no {args.min_votes} confident photos agree): {seen}", flush=True)

    time.sleep(max(0.0, args.interval - (time.time() - started)))
