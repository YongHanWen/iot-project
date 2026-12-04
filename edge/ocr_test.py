#!/usr/bin/env python3
"""
ocr_test.py - run the OCR on saved photos and show what it read.

  python3 ocr_test.py photos/*.jpg            # boxes follow the display (same as meter_agent.py)
  python3 ocr_test.py --fixed photos/*.jpg    # boxes stay where calibration.json put them

For each photo it prints the reading, the confidence, and how the boxes were placed:
  check  = the boxes from the previous photo were still right
  track  = the display had moved, the boxes were re-fitted near the old position
  search = the whole photo was searched (after a big move)
  fail   = the digits could not be read in this photo
and saves a debug picture in debug/ (black/white digits, 7 zones per digit: green = lit, grey = off).
"""
import os
import sys

import cv2
import sevenseg
from tracker import Tracker

args = sys.argv[1:]
fixed = "--fixed" in args
paths = [a for a in args if a != "--fixed"]
if not paths:
    sys.exit("usage: python3 ocr_test.py [--fixed] photos/*.jpg")

calib = sevenseg.load_calibration() if os.path.exists("calibration.json") else None
if fixed and calib is None:
    sys.exit("--fixed needs calibration.json: run  python3 calibrate.py  first")
tracker = Tracker(calib, search_every_s=0)
os.makedirs("debug", exist_ok=True)
ok = 0
for path in paths:
    img = cv2.imread(path)
    if img is None:
        print(f"{path}: could not open")
        continue
    if fixed:
        r = sevenseg.read_display(img, calib)
        r["how"], r["ms"] = "fixed", 0
    else:
        r = tracker.read(img)
    good = r["value"] is not None and r["confidence"] >= 0.8
    ok += good
    print(f"{'OK ' if good else 'LOW'} {os.path.basename(path)}  ->  {r['text']}   "
          f"confidence {r['confidence']:.2f}   boxes: {r['how']} ({r['ms']} ms)")
    if "flat" in r:
        name = os.path.splitext(os.path.basename(path))[0]
        cv2.imwrite(os.path.join("debug", name + "_debug.png"), sevenseg.debug_image(r))

print(f"\n{ok} of {len(paths)} photos read with confidence >= 0.8. Debug pictures are in debug/")
