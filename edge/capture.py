#!/usr/bin/env python3
"""
capture.py - take photos with the Pi camera and save them in photos/.

  python3 capture.py                         # one photo
  python3 capture.py --count 60 --interval 5 # 60 photos, one every 5 s (5 minutes)
  python3 capture.py --exposure 20000        # fixed 1/50 s exposure (try this if you see stripes)
"""
import argparse
import os
import time
from datetime import datetime

import cv2
from camera import open_camera, grab

ap = argparse.ArgumentParser()
ap.add_argument("--count", type=int, default=1, help="number of photos")
ap.add_argument("--interval", type=float, default=5.0, help="seconds between photos")
ap.add_argument("--exposure", type=int, default=None, help="fixed exposure in microseconds")
ap.add_argument("--out", default="photos", help="folder to save into")
args = ap.parse_args()

os.makedirs(args.out, exist_ok=True)
cam = open_camera(exposure_us=args.exposure)
print("camera ready")
try:
    for i in range(args.count):
        frame = grab(cam)
        name = os.path.join(args.out, datetime.now().strftime("photo_%Y%m%d_%H%M%S.jpg"))
        cv2.imwrite(name, frame)
        print(f"[{i + 1}/{args.count}] saved {name}")
        if i + 1 < args.count:
            time.sleep(args.interval)
finally:
    cam.stop()
