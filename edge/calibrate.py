#!/usr/bin/env python3
"""
calibrate.py - tell the program where the digits are. Do this ONCE (again only if the camera moves).

AUTOMATIC (default) - runs in the normal VS Code terminal, no window needed:
  python3 calibrate.py                      # takes a new photo and finds the digits itself
  python3 calibrate.py photos/photo_X.jpg   # or use a photo you already took
  -> saves calibration.json, plus calibration_check.png: open it in VS Code to check
     (red outline = where it found the digits; bottom strip = what the OCR reads)

MANUAL (backup, if automatic fails) - needs the Pi desktop (Raspberry Pi Connect -> Screen sharing -> Terminal):
  python3 calibrate.py --manual photos/photo_X.jpg
  Click the 4 corners of the DIGIT AREA: 1 top-left of first digit, 2 top-right of last digit,
  3 bottom-right of last digit, 4 bottom-left of first digit (follow the slant; leave out the
  decimal dot after the last digit and the "kWh" label).
  Keys:  [ / ] smaller / bigger gap between digits   r redo   s save   q quit
  The window can be resized by dragging its edge; use --scale 0.4 to start it smaller.
"""
import argparse
import json
import sys

import cv2
import numpy as np
import sevenseg

ap = argparse.ArgumentParser()
ap.add_argument("image", nargs="?", help="photo to calibrate on (default: take one now)")
ap.add_argument("--manual", action="store_true", help="click the corners yourself")
ap.add_argument("--digits", type=int, default=6, help="number of digits on the display")
ap.add_argument("--decimals", type=int, default=1, help="digits after the decimal point")
ap.add_argument("--exposure", type=int, default=None, help="fixed exposure (if taking a new photo)")
ap.add_argument("--scale", type=float, default=0.55, help="manual mode: window size (0.3-1.0)")
ap.add_argument("--out", default="calibration.json")
ap.add_argument("--time-limit", type=float, default=90,
                help="automatic mode: give up after this many seconds in total (default 90)")
args = ap.parse_args()

# ---------- get the photo ----------
cam = None
if args.image:
    img = cv2.imread(args.image)
    if img is None:
        sys.exit(f"Could not open {args.image}")
else:
    from camera import open_camera, grab
    cam = open_camera(exposure_us=args.exposure)
    img = grab(cam)
    cv2.imwrite("calibration_photo.jpg", img)
    print("took a new photo: calibration_photo.jpg")


def save(cal, result):
    with open(args.out, "w") as f:
        json.dump(cal, f, indent=2)
    # check picture: photo with the digit area outlined, plus what the OCR reads
    view = img.copy()
    cv2.polylines(view, [np.int32(cal["quad"])], True, (0, 0, 255), 3)
    dbg = sevenseg.debug_image(result)
    dbg = cv2.resize(dbg, (view.shape[1], int(dbg.shape[0] * view.shape[1] / dbg.shape[1])))
    cv2.imwrite("calibration_check.png", np.vstack([view, dbg]))
    print(f"saved {args.out}  (reads {result['text']}, confidence {result['confidence']:.2f})")
    print("open calibration_check.png to check: the red outline should hug the 6 digits")


# ---------- automatic ----------
if not args.manual:
    import time
    import autocal
    end = time.time() + args.time_limit
    print(f"searching the photo for the digits (usually a few seconds; gives up after {args.time_limit:.0f} s) ...", flush=True)
    cal, result = autocal.auto_calibrate(img, args.digits, args.decimals, time_limit=max(1.0, end - time.time()))
    tries = 1
    while cal is None and cam is not None and tries < 4 and time.time() < end - 2:   # a digit may have been mid-change
        print(f"  not found ({result}); trying a new photo ({tries + 1} of 4) ...", flush=True)
        time.sleep(1.5)
        img = grab(cam)
        cv2.imwrite("calibration_photo.jpg", img)
        cal, result = autocal.auto_calibrate(img, args.digits, args.decimals, time_limit=max(1.0, end - time.time()))
        tries += 1
    if cam is not None:
        cam.stop()
    if cal is None:
        # save a picture of what it found, to see what went wrong
        view = img.copy()
        d = autocal.last_debug
        if "hull" in d:
            cv2.polylines(view, [d["hull"]], True, (255, 0, 0), 2)           # blue: the area it took for the display
        if "quad" in d:
            cv2.polylines(view, [np.int32(d["quad"])], True, (0, 0, 255), 2)  # red: where it placed the digits
        if "result" in d:
            dbg = sevenseg.debug_image(d["result"])
            dbg = cv2.resize(dbg, (view.shape[1], int(dbg.shape[0] * view.shape[1] / dbg.shape[1])))
            view = np.vstack([view, dbg])
        cv2.imwrite("calibration_debug.png", view)
        print(f"Automatic calibration failed: {result}")
        print("Saved calibration_debug.png (blue = area taken as the display, red = where it placed the digits).")
        print("Tips: the whole row of digits must be in the photo, sharp, without glare, in LCD style;")
        print("      or click the corners yourself:  python3 calibrate.py --manual calibration_photo.jpg")
        sys.exit(1)
    save(cal, result)
    print(f">>> It read {result['text']}. Check that this is what the display showed.")
    sys.exit(0)

if cam is not None:
    cam.stop()

# ---------- manual (clicking) ----------
scale = args.scale
points = []
gap = sevenseg.DEFAULT_GAP
LABELS = ["1 top-left (first digit)", "2 top-right (last digit)",
          "3 bottom-right (last digit)", "4 bottom-left (first digit)"]


def on_click(event, x, y, flags, param):
    if event == cv2.EVENT_LBUTTONDOWN and len(points) < 4:
        points.append([x / scale, y / scale])


def calib():
    return {"quad": points, "digits": args.digits, "decimals": args.decimals, "gap": round(gap, 3)}


cv2.namedWindow("photo", cv2.WINDOW_NORMAL)            # resizable window
cv2.resizeWindow("photo", int(img.shape[1] * scale), int(img.shape[0] * scale))
cv2.setMouseCallback("photo", on_click)
print(__doc__)
result = None

while True:
    view = cv2.resize(img, None, fx=scale, fy=scale)
    for i, (px, py) in enumerate(points):
        cv2.circle(view, (int(px * scale), int(py * scale)), 4, (0, 0, 255), -1)
        cv2.putText(view, str(i + 1), (int(px * scale) + 6, int(py * scale) - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
    if len(points) == 4:
        pts = (np.array(points) * scale).astype(np.int32)
        cv2.polylines(view, [pts], True, (0, 0, 255), 1)
        result = sevenseg.read_display(img, calib(), refine=False)
        cv2.imshow("what the OCR sees", sevenseg.debug_image(result))
        msg = f"reads {result['text']} conf {result['confidence']:.2f} gap {gap:.2f} | [ ] s r q"
    else:
        msg = f"click {LABELS[len(points)]}"
    cv2.rectangle(view, (0, 0), (view.shape[1], 24), (0, 0, 0), -1)
    cv2.putText(view, msg, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    cv2.imshow("photo", view)

    key = cv2.waitKey(50) & 0xFF
    if key == ord("q"):
        break
    elif key == ord("r"):
        points.clear()
        try:
            cv2.destroyWindow("what the OCR sees")
        except cv2.error:
            pass
    elif key == ord("["):
        gap = max(0.0, gap - 0.02)
    elif key == ord("]"):
        gap = min(1.5, gap + 0.02)
    elif key == ord("s") and len(points) == 4:
        save(calib(), result)

cv2.destroyAllWindows()
