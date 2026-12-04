#!/usr/bin/env python3
"""
env_test.py - check the AM2302 (DHT22) temperature/humidity sensor on its own.

  python3 env_test.py            # one reading every 3 seconds, Ctrl+C to stop

Breathe on the sensor: humidity should rise within a few seconds.
"""
import time
from datetime import datetime

from env_sensor import EnvSensor

s = EnvSensor()
if not s.found:
    raise SystemExit(
        "Sensor driver not found.\n"
        "1. Check that /boot/firmware/config.txt has the line:  dtoverlay=dht11,gpiopin=4\n"
        "2. Reboot:  sudo reboot\n"
        "3. Check the wiring: red=3.3V (pin 1), black=GND (pin 6), yellow=GPIO4 (pin 7)")
print(f"sensor found at {s.device}")
while True:
    r = s.read()
    now = datetime.now().strftime("%H:%M:%S")
    if r:
        print(f"{now}  {r['temp_c']:5.1f} C   {r['rh']:5.1f} %RH   dew point {r['dew_point_c']:5.1f} C"
              f"   (good reads {s.ok_reads}, missed {s.failed_reads})", flush=True)
    else:
        print(f"{now}  no reading this time (missed {s.failed_reads}) - check the yellow wire if this repeats",
              flush=True)
    time.sleep(3)
