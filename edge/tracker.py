"""
tracker.py - keep the digit boxes on the digits, photo after photo.

Why: calibration.json records where the digits were at ONE moment. If the camera sags,
the tablet slides, or someone changes the distance or angle, those boxes no longer sit
on the digits and every reading fails. This module re-finds the digits in every photo,
so the boxes follow the display.

How (three levels, cheapest first):
  1. CHECK   (~10 ms)  read with the current boxes. If the reading is clean and no
                       segment pixels fall outside the boxes, the boxes are still right.
  2. TRACK   (~50-150 ms) look for the digit segments only NEAR where they were last time,
                       re-fit the 4 corners from them (handles shift, tilt, distance,
                       perspective), and try gaps close to the last one.
  3. SEARCH  (~1-3 s, rare) full automatic calibration of the whole photo
                       (the same as calibrate.py). Only if tracking fails, e.g. after a big move.

Usage:
    tr = Tracker(calib)              # calib = dict from calibration.json, or None
    r  = tr.read(img)                # same result dict as sevenseg.read_display, plus r["how"]
    tr.calib                         # the up-to-date calibration (save it if you like)
"""
import time

import cv2
import numpy as np

import autocal
import sevenseg


def fit_check(img, calib):
    """Read with these boxes and judge whether they still sit on the digits.
    Returns (ok, result). ok = clean reading AND (almost) no segment pixels between the boxes."""
    score, cal, r = autocal._score(img, np.float32(calib["quad"]), calib["digits"],
                                   calib["decimals"], calib["gap"])
    # _score sets value=None when >6 % of segment pixels lie outside the boxes
    ok = r["value"] is not None and r["confidence"] >= 0.9
    return ok, r


def _local_segments(gray, quad, grow=1.6):
    """Segment blobs inside an area around the last known digit row.
    grow = how far around the last row to look (1.6 = 60 % bigger in every direction)."""
    c = quad.mean(0)
    hull = (c + (quad - c) * grow).astype(np.int32)
    h, w = gray.shape
    hull[:, 0] = np.clip(hull[:, 0], 0, w - 1)
    hull[:, 1] = np.clip(hull[:, 1], 0, h - 1)
    return autocal._segments(gray, cv2.convexHull(hull))


def _face_segments(gray, quad, grow=2.4):
    """Segment blobs inside the bright display face that contains the last digit row.
    Looking only inside the face keeps out the tablet's edge, the case and the desk."""
    c = quad.mean(0)
    area = (c + (quad - c) * grow)
    h, w = gray.shape
    x0, y0 = np.clip(area.min(0).astype(int), 0, [w - 1, h - 1])
    x1, y1 = np.clip(area.max(0).astype(int) + 1, 1, [w, h])
    roi = gray[y0:y1, x0:x1]
    if roi.size < 2000:
        return []
    _, bw = cv2.threshold(roi, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cx, cy = float(c[0] - x0), float(c[1] - y0)
    face = None
    for cont in contours:                          # the bright area that holds the middle of the last row
        hull = cv2.convexHull(cont)
        if cv2.pointPolygonTest(hull, (cx, cy), False) >= 0:
            if face is None or cv2.contourArea(hull) > cv2.contourArea(face):
                face = hull
    if face is None or cv2.contourArea(face) < 0.3 * cv2.contourArea(quad.astype(np.float32)):
        return []
    return autocal._segments(gray, face + np.int32([x0, y0]))


def _drop_far_blobs(segs, quad, digits, gap):
    """Remove blobs separated from the rest of the row by more than ~1.6 digit widths
    (bits of the tablet edge or the case that sit in line with the digits)."""
    if len(segs) < 9:
        return segs
    row_len = float(np.linalg.norm(quad[1] - quad[0]) + np.linalg.norm(quad[2] - quad[3])) / 2
    cell = row_len / (digits + (digits - 1) * gap)
    d = (quad[1] - quad[0]) / max(1e-6, np.linalg.norm(quad[1] - quad[0]))
    u = np.array([s.mean(0) @ d for s in segs])
    order = np.argsort(u)
    groups, cur = [], [order[0]]
    for a, b in zip(order[:-1], order[1:]):
        if u[b] - u[a] > 1.6 * cell:
            groups.append(cur); cur = []
        cur.append(b)
    groups.append(cur)
    main = max(groups, key=lambda g: sum(len(segs[i]) for i in g))
    return [segs[i] for i in sorted(main)]


def track(img, calib, gray=None):
    """Re-find the digits near their last position. Returns (new_calib, result) or (None, reason)."""
    digits, decimals, gap0 = calib["digits"], calib["decimals"], calib["gap"]
    q0 = np.float32(calib["quad"])
    if gray is None:
        gray = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    best = None
    finders = (lambda: _face_segments(gray, q0), lambda: _local_segments(gray, q0, 1.6),
               lambda: _local_segments(gray, q0, 2.4))
    for find in finders:                           # display face first; plain areas around the row as backup
        segs = find()
        if segs:
            segs = _drop_far_blobs(segs, q0, digits, gap0)
        if not segs or len(segs) < 8:
            continue
        order = np.argsort([s[:, 0].mean() for s in segs])
        by_x = [segs[i] for i in order]
        sizes = np.array([len(s) for s in segs], float)
        for drop_l, drop_r in ((0, 0), (0, 1), (1, 0), (1, 1), (0, 2)):   # "kWh" / a finger next to the row
            sub = by_x[drop_l:len(by_x) - drop_r]
            if len(sub) < 8:
                continue
            quad = autocal._row_quad(sub)
            if quad is None:
                continue
            for g in (gap0, gap0 - 0.02, gap0 + 0.02, gap0 - 0.04, gap0 + 0.04):
                t = autocal._score(img, quad, digits, decimals, g)
                # the row must contain (nearly) all segment blobs found, else it covers only part of the number
                q = np.float32(t[1]["quad"]); qc = q.mean(0)
                q = (qc + (q - qc) * 1.08).astype(np.float32)
                inside = np.array([cv2.pointPolygonTest(q, (float(s[:, 0].mean()), float(s[:, 1].mean())), False) >= 0
                                   for s in segs])
                if sizes[inside].sum() < 0.93 * sizes.sum():
                    continue
                if best is None or t[0] > best[0]:
                    best = t
                if autocal._good(t) and t[2]["confidence"] >= 0.95:
                    return t[1], t[2]
        if best is not None and autocal._good(best):
            break
    if best is None or best[2]["value"] is None:
        return None, "digits not found near their last position"
    if best[2]["confidence"] < 0.95:               # nearly right: nudge each corner a little
        q = np.float32(best[1]["quad"]); g = best[1]["gap"]
        step = 0.015 * float(np.linalg.norm(q[1] - q[0]))
        for ci in range(4):
            for dx, dy in ((step, 0), (-step, 0), (0, step), (0, -step)):
                q2 = q.copy(); q2[ci] += (dx, dy)
                t = autocal._score(img, q2, digits, decimals, g)
                if t[0] > best[0] + 1e-6:
                    best, q = t, q2
    if autocal._good(best):
        return best[1], best[2]
    return None, "digits not found near their last position"


class Tracker:
    def __init__(self, calib=None, digits=6, decimals=1, full_search=True,
                 search_time_limit=3.0, search_every_s=10.0):
        """search_time_limit: longest a full search may take (seconds).
        search_every_s: at most one full search per this many seconds, so a hand in front of
        the camera or a dark screen cannot keep the program busy searching."""
        self.calib = calib
        self.digits = calib["digits"] if calib else digits
        self.decimals = calib["decimals"] if calib else decimals
        self.full_search = full_search
        self.search_time_limit = search_time_limit
        self.search_every_s = search_every_s
        self._last_search = -1e9
        self._failed_searches = 0     # time-limited searches in a row that found nothing
        self.changed = False          # True when the boxes were moved since the last save
        self.stats = {"check": 0, "track": 0, "search": 0, "fail": 0}

    def read(self, img):
        """Read one photo, moving the boxes first if the display has moved."""
        t0 = time.time()
        # 1. CHECK: boxes still right?
        if self.calib is not None:
            ok, r = fit_check(img, self.calib)
            if ok:
                return self._done(r, "check", t0)
            # 2. TRACK: look near the last position
            gray = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (5, 5), 0)
            cal, r2 = track(img, self.calib, gray)
            if cal is not None:
                self.calib, self.changed = cal, True
                return self._done(r2, "track", t0)
        else:
            r = None
        # 3. SEARCH: whole photo
        if self.full_search and time.time() - self._last_search >= self.search_every_s:
            self._last_search = time.time()
            # A quick (time-limited) search is enough after a small bump. If it already failed once,
            # the display has probably moved a lot (or calibration.json is from an old position), and a
            # slow Pi needs longer than the quick limit: search properly, without the short limit.
            quick = self.calib is not None and self._failed_searches == 0
            cal, r3 = autocal.auto_calibrate(img, self.digits, self.decimals,
                                             time_limit=self.search_time_limit if quick else 30.0)
            if cal is None and quick:          # quick search ran out of time: do the full one right away
                cal, r3 = autocal.auto_calibrate(img, self.digits, self.decimals, time_limit=30.0)
            if cal is None:
                self._failed_searches += 1
            if cal is not None:
                self._failed_searches = 0
                self.calib, self.changed = cal, True
                return self._done(r3, "search", t0)
        if r is None:      # never calibrated and nothing found: return an empty reading
            r = {"text": "?" * self.digits, "value": None, "confidence": 0.0}
        return self._done(r, "fail", t0)

    def _done(self, r, how, t0):
        self.stats[how] += 1
        r["how"] = how
        r["ms"] = int((time.time() - t0) * 1000)
        return r

    def save(self, path="calibration.json"):
        import json
        if self.calib is not None:
            with open(path, "w") as f:
                json.dump(self.calib, f, indent=2)
        self.changed = False
