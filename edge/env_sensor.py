"""
env_sensor.py - temperature and humidity from the AM2302 (DHT22) sensor.

The sensor is read by Raspberry Pi OS's own driver, so no extra Python library is needed.
Turn the driver on once by adding this line to /boot/firmware/config.txt and rebooting:

    dtoverlay=dht11,gpiopin=4

(the driver is called "dht11" but it reads the DHT22/AM2302 too). The readings then appear as
files under /sys/bus/iio/devices/iio:deviceN/ :
    in_temp_input               temperature in thousandths of a degree C  (e.g. 27300 = 27.3 C)
    in_humidityrelative_input   relative humidity in thousandths of a %   (e.g. 65100 = 65.1 %)

The sensor is slow and sometimes misses a read (the file then gives an I/O error). This module
retries, throws away impossible values and sudden spikes, and smooths over the last 3 reads.
"""
import glob
import math
import os
import time
from collections import deque

SYSFS = os.environ.get("ENV_SYSFS", "/sys/bus/iio/devices")


def find_device():
    """Folder of the DHT driver, or None if the driver isn't loaded."""
    for d in sorted(glob.glob(os.path.join(SYSFS, "iio:device*"))):
        try:
            with open(os.path.join(d, "name")) as f:
                if f.read().strip().startswith("dht11"):
                    return d
        except OSError:
            pass
    return None


def dew_point(temp_c, rh):
    """Dew point (C): the temperature at which water would condense out of this air.
    Magnus formula with the Alduchov & Eskridge (1996) coefficients, same as the backend."""
    b, c = 17.625, 243.04
    g = math.log(max(rh, 0.1) / 100.0) + b * temp_c / (c + temp_c)
    return c * g / (b - g)


class EnvSensor:
    def __init__(self, device=None, tries=5):
        self.device = device or find_device()
        self.tries = tries
        self.history = deque(maxlen=3)          # last good (temp, rh) pairs
        self.ok_reads = 0
        self.failed_reads = 0

    @property
    def found(self):
        return self.device is not None

    def _read_once(self):
        with open(os.path.join(self.device, "in_temp_input")) as f:
            t = int(f.read().strip()) / 1000.0
        with open(os.path.join(self.device, "in_humidityrelative_input")) as f:
            h = int(f.read().strip()) / 1000.0
        return t, h

    def read(self):
        """Return a dict with temp_c, rh, dew_point_c, or None if the sensor couldn't be read."""
        if not self.found:
            return None
        for attempt in range(self.tries):
            try:
                t, h = self._read_once()
            except (OSError, ValueError):            # missed read: normal now and then
                self.failed_reads += 1
                time.sleep(0.6)
                continue
            if not (-40 <= t <= 80 and 0 <= h <= 100):           # outside what the AM2302 can measure
                self.failed_reads += 1
                continue
            if self.history:                                    # a jump this big in seconds is a bad read
                mt = sorted(x[0] for x in self.history)[len(self.history) // 2]
                mh = sorted(x[1] for x in self.history)[len(self.history) // 2]
                if abs(t - mt) > 5 or abs(h - mh) > 20:
                    self.failed_reads += 1
                    self.history.clear()        # if the jump is real, the next reads will confirm it
                    self.history.append((t, h))
                    continue
            self.history.append((t, h))
            self.ok_reads += 1
            ts = sorted(x[0] for x in self.history)
            hs = sorted(x[1] for x in self.history)
            t, h = ts[len(ts) // 2], hs[len(hs) // 2]          # median of the last 3: smooths noise
            return {"temp_c": round(t, 1), "rh": round(h, 1), "dew_point_c": round(dew_point(t, h), 1)}
        return None
