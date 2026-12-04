"""
camera.py - open the Pi camera ONCE, let it adjust, then lock exposure.

Why: re-opening the camera for every photo is slow (1-2 s warm-up each time) and
leaks memory over long runs. A locked exposure also makes every photo equally
bright, which keeps the OCR threshold stable.
"""
import time
from picamera2 import Picamera2

SIZE = (1280, 960)


def open_camera(size=SIZE, exposure_us=None, settle_s=2.0):
    """Start the camera and lock its brightness/colour settings.
    exposure_us: force a fixed exposure in microseconds (e.g. 20000 = 1/50 s).
                 Useful for screens and LED displays that flicker. None = automatic, then locked."""
    cam = Picamera2()
    # Video configuration = continuous stream we can grab frames from quickly
    cam.configure(cam.create_video_configuration(main={"size": size, "format": "RGB888"}))
    cam.start()
    time.sleep(settle_s)                     # let auto-exposure and white balance settle
    md = cam.capture_metadata()
    controls = {
        "AeEnable": False,
        "AwbEnable": False,
        "ExposureTime": int(exposure_us or md["ExposureTime"]),
        "AnalogueGain": md["AnalogueGain"],
    }
    if "ColourGains" in md:
        controls["ColourGains"] = md["ColourGains"]
    cam.set_controls(controls)
    time.sleep(0.5)                          # let the locked settings take effect
    return cam


def grab(cam):
    """One frame as an OpenCV image (BGR order, ready for cv2 functions)."""
    return cam.capture_array()
