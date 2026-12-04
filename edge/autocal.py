"""
autocal.py - find the digits automatically (no clicking).

Works for dark digits on a light display (LCD style), at any reasonable camera angle:
  1. candidates : bright areas of the photo that could be the display face
  2. segments   : inside a candidate, find the dark bar-shaped blobs (the lit segments)
  3. geometry   : measure the digit row from the segments themselves:
                    - its direction (so a rotated display is fine)
                    - a line along the tops and a line along the bottoms of the digits
                    - how much the digits lean, at the left end and at the right end
                  -> 4 corners of the digit row, correct even when seen at an angle
  4. check      : read the digits with those corners (trying different gaps between digits)
                  and accept only if all digits read clearly
"""
import cv2
import numpy as np
import sevenseg

last_debug = {}          # filled in on every run, for the debug picture


# ---------------------------------------------------------------- 1. candidates
def _candidates(gray, max_n=8):
    """Bright blobs that could be the display face, biggest first (as convex outlines)."""
    img_area = gray.shape[0] * gray.shape[1]
    otsu, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    found = []
    for t in sorted({int(otsu)} | set(range(70, 231, 20))):
        _, bw = cv2.threshold(gray, t, 255, cv2.THRESH_BINARY)
        bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))   # fill in the dark digits
        contours, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            area = cv2.contourArea(c)
            if 0.01 * img_area <= area <= 0.95 * img_area:
                found.append((area, cv2.convexHull(c)))
    found.sort(key=lambda f: -f[0])
    kept = []
    for area, hull in found:                       # drop near-duplicates (same blob at another threshold)
        x, y, w, h = cv2.boundingRect(hull)
        dup = False
        for _, (x2, y2, w2, h2) in kept:
            ix = max(0, min(x + w, x2 + w2) - max(x, x2)); iy = max(0, min(y + h, y2 + h2) - max(y, y2))
            if ix * iy > 0.8 * max(w * h, w2 * h2):
                dup = True
                break
        if not dup:
            kept.append((hull, (x, y, w, h)))
        if len(kept) >= max_n:
            break
    return [k[0] for k in kept]


# ---------------------------------------------------------------- 2. segments
def _segments(gray, hull):
    """Dark bar-shaped blobs inside the candidate. Returns a list of (N,2) pixel arrays (x, y)."""
    x, y, w, h = cv2.boundingRect(hull)
    mask = np.zeros(gray.shape, np.uint8)
    cv2.fillConvexPoly(mask, hull, 255)
    mask = cv2.erode(mask, np.ones((7, 7), np.uint8))[y:y + h, x:x + w]
    g = gray[y:y + h, x:x + w].copy()
    inside = mask > 0
    if inside.sum() < 500:
        return []
    g[~inside] = int(np.median(g[inside]))                      # pretend everything outside is plain face
    k = int(0.12 * np.sqrt(inside.sum())) | 1                   # wider than a segment is thick
    k = max(15, k)
    bg = cv2.morphologyEx(g, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    norm = cv2.divide(g, bg, scale=255)                         # lighting evened out: face ~255, segments dark
    thr, _ = cv2.threshold(norm[inside].reshape(-1, 1), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    dark = ((norm < thr) & inside).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(dark)
    edge = inside & ~(cv2.erode(mask, np.ones((5, 5), np.uint8)) > 0)
    touching = set(np.unique(labels[edge]))                     # blobs on the border are bezel, not digits
    ids = [i for i in range(1, n) if i not in touching and stats[i][4] >= 30]
    if len(ids) < 8:
        return []
    length = {i: max(stats[i][2], stats[i][3]) for i in ids}
    # Segments are the biggest family of similar-sized blobs (text like "kWh" and dots are smaller).
    best_ids, lens = [], sorted(set(length.values()))
    for L in lens:
        fam = [i for i in ids if L <= length[i] <= 2.2 * L]
        if len(fam) >= len(best_ids):
            best_ids = fam
    if len(best_ids) < 8:
        return []
    out = []
    for i in best_ids:
        ys, xs = np.nonzero(labels == i)
        out.append(np.column_stack([xs + x, ys + y]).astype(np.float64))
    return out


# ---------------------------------------------------------------- 3. geometry
def _fit_edge(t, v, keep):
    """Fit v = a*t + b to the outermost points. keep=-1 keeps the smallest v (top edge),
    keep=+1 the largest (bottom edge). Points from inner parts get dropped."""
    t, v = np.asarray(t, float), np.asarray(v, float)
    sel = np.ones(len(t), bool)
    a = b = 0.0
    for _ in range(5):
        if sel.sum() < 2:
            return None
        a, b = np.polyfit(t[sel], v[sel], 1)
        resid = (v - (a * t + b)) * keep          # > 0 = further out than the line
        tol = max(1.5, np.percentile(np.abs(resid[sel]), 50))
        sel = resid >= -tol
    return a, b


def _row_quad(segs):
    """4 corners [TL, TR, BR, BL] (image pixels) of the digit row, from the segment blobs."""
    pts = np.vstack(segs)
    c = pts.mean(0)
    # direction of the row = main axis of all segment pixels
    w_, v_ = np.linalg.eigh(np.cov((pts - c).T))
    d = v_[:, np.argmax(w_)]
    if d[0] < 0:
        d = -d
    nrm = np.array([-d[1], d[0]])                 # pointing "down" the display

    def to_uv(p):
        q = p - c
        return q @ d, q @ nrm

    U, V = to_uv(pts)
    # lean of the digits: direction of each upright segment, as a function of position along the row
    us, ks = [], []
    for s in segs:
        u, v = to_uv(s)
        if (v.max() - v.min()) > 1.3 * (u.max() - u.min()) and len(u) >= 20:
            ks.append(np.polyfit(v, u, 1)[0]); us.append(u.mean())
    if len(ks) < 2:
        return None
    us, ks = np.array(us), np.array(ks)
    if len(ks) >= 5 and us.max() - us.min() > 0.4 * (U.max() - U.min()):
        k1, k0 = np.polyfit(us, ks, 1)
        res = ks - (k1 * us + k0)
        good = np.abs(res) <= 2.5 * max(1e-3, np.median(np.abs(res)))
        if good.sum() >= 4:
            k1, k0 = np.polyfit(us[good], ks[good], 1)
    else:
        k1, k0 = 0.0, float(np.median(ks))
    lean = lambda u: k1 * u + k0
    # top and bottom lines: outline of the row, sampled along it
    bins = np.round(U / 3).astype(int)
    bins -= bins.min()
    vmin = np.full(bins.max() + 1, np.inf); vmax = np.full(bins.max() + 1, -np.inf)
    np.minimum.at(vmin, bins, V); np.maximum.at(vmax, bins, V)
    ok = np.isfinite(vmin)
    ub = (np.arange(len(vmin)) * 3 + np.round(U.min() / 3) * 3)[ok]
    top, bot = _fit_edge(ub, vmin[ok], -1), _fit_edge(ub, vmax[ok], +1)
    if top is None or bot is None:
        return None
    # left and right lines: leaning like the digits there, touching the outermost segment
    kL = lean(U.min()); cL = np.min(U - kL * V)
    kR = lean(U.max()); cR = np.max(U - kR * V)

    def corner(h_line, k, cc):                    # h: v = a*u + b ; side: u = k*v + cc
        a, b = h_line
        v = (a * cc + b) / (1 - a * k)
        return c + (k * v + cc) * d + v * nrm

    return np.float32([corner(top, kL, cL), corner(top, kR, cR), corner(bot, kR, cR), corner(bot, kL, cL)])


# ---------------------------------------------------------------- 4. check
def _score(img, quad, digits, decimals, gap):
    cal = {"quad": [list(map(float, p)) for p in quad], "digits": digits, "decimals": decimals,
           "gap": round(float(gap), 3)}
    r = sevenseg.read_display(img, cal)
    # segment pixels that fall in the gaps BETWEEN digit boxes mean the boxes are in the wrong place
    bw = r["bw"]; m = sevenseg.MARGIN
    col = bw[m:m + sevenseg.CELL_H].sum(0).astype(np.float64)
    in_cell = np.zeros(len(col), bool)
    for i in range(digits):
        x = sevenseg.cell_x(i, gap) + r["shifts"][i][0]
        in_cell[max(0, x - 2):x + sevenseg.CELL_W + 2] = True
    stray = col[~in_cell].sum() / max(1.0, col.sum())
    if stray > 0.06:                 # too much left unexplained: not a believable fit
        r["value"] = None
    s = r["confidence"] + 0.2 * float(np.mean(r["digit_conf"])) + (0.5 if r["value"] is not None else 0) \
        - 2.0 * max(0.0, stray - 0.04)
    return s, cal, r


def _good(t):
    return t[2]["value"] is not None and t[2]["confidence"] >= 0.9


def _search(img, quad, digits, decimals, thorough=False, deadline=None):
    """Try different gaps between digits. thorough=True also tries a first digit that has no
    left-hand segments (1, 3 or 7), where the row really starts further left than its first blob."""
    coarse = np.arange(0.20, 0.701, 0.04)
    best = max((_score(img, quad, digits, decimals, g) for g in coarse), key=lambda t: t[0])
    g0 = best[1]["gap"]
    best = max([best] + [_score(img, quad, digits, decimals, g0 + d) for d in (-0.02, 0.02)], key=lambda t: t[0])
    if thorough and not _good(best):
        along, along_b = quad[1] - quad[0], quad[2] - quad[3]
        for ext in (0.05, 0.10, 0.15, 0.75, 0.82, 0.89):                  # in digit widths
            if deadline is not None and __import__("time").time() > deadline:
                break
            for g in coarse:
                frac = ext / (digits + (digits - 1) * g - ext)
                q = quad.copy()
                q[0] = quad[0] - frac * along
                q[3] = quad[3] - frac * along_b
                t = _score(img, q, digits, decimals, g)
                if t[0] > best[0]:
                    best = t
    # small polish of each corner
    if best[2]["value"] is not None and best[2]["confidence"] < 0.95:
        q = np.float32(best[1]["quad"]); g = best[1]["gap"]
        step = 0.015 * float(np.linalg.norm(q[1] - q[0]))
        for ci in range(4):
            for dx, dy in ((step, 0), (-step, 0), (0, step), (0, -step)):
                q2 = q.copy(); q2[ci] += (dx, dy)
                t = _score(img, q2, digits, decimals, g)
                if t[0] > best[0] + 1e-6:
                    best, q = t, q2
    return best


def auto_calibrate(img, digits=6, decimals=1, time_limit=None):
    """Return (calibration dict, reading) or (None, reason). Details for a debug picture
    are left in autocal.last_debug. time_limit (seconds): give up after this long
    (used while running live, so one hard photo cannot stall the readings)."""
    import time
    deadline = None if time_limit is None else time.time() + time_limit
    last_debug.clear()
    gray = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    cands = _candidates(gray)
    if not cands:
        return None, "no bright area that could be a display was found in the photo"
    best, seen_segments = None, False
    # Pass 1 is quick; pass 2 (only if needed) also handles a first digit without left-hand segments.
    for thorough in (False, True):
        for hull in cands:
            segs = _segments(gray, hull)
            if not segs:
                continue
            # Something next to the digits (the "kWh" label, a fingertip) can look like a segment.
            # So if the full set does not read cleanly, retry without the outermost blob(s).
            order = np.argsort([s_[:, 0].mean() for s_ in segs])
            by_x = [segs[i] for i in order]
            for drop_l, drop_r in ((0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (0, 3), (2, 0)):
                if deadline is not None and time.time() > deadline:
                    break
                sub = by_x[drop_l:len(by_x) - drop_r]
                if len(sub) < 8:
                    continue
                quad = _row_quad(sub)
                if quad is None:
                    continue
                seen_segments = True
                t = _search(img, quad, digits, decimals, thorough, deadline)
                # The digit row must contain (nearly) all the segment blobs that were found.
                # Otherwise the boxes were fitted to only part of the number.
                q = np.float32(t[1]["quad"]); qc = q.mean(0)
                q = (qc + (q - qc) * 1.08).astype(np.float32)
                sizes = np.array([len(s_) for s_ in segs], float)
                inside = np.array([cv2.pointPolygonTest(q, (float(s_[:, 0].mean()), float(s_[:, 1].mean())), False) >= 0
                                   for s_ in segs])
                if sizes[inside].sum() < 0.93 * sizes.sum():
                    t[2]["value"] = None
                    t = (t[0] - 1.0, t[1], t[2])
                if best is None or t[0] > best[0]:
                    best = t
                    last_debug.update(hull=hull, quad=np.float32(t[1]["quad"]), result=t[2])
                if _good(t):
                    break
            if best is not None and _good(best):
                break
        if best is not None and _good(best):
            break
    if best is None:
        last_debug.update(hull=cands[0])
        return None, ("found a bright area but no digit segments inside it" if not seen_segments
                      else "found segments but could not work out the digit row")
    _, cal, r = best
    if r["value"] is None or r["confidence"] < 0.8:
        return None, f"found the digits but could not read them clearly (best guess {r['text']}, confidence {r['confidence']:.2f})"
    return cal, r
