"""
sevenseg.py - read a 7-segment display from a photo.

How it works (for one photo):
  1. warp      : use the 4 corners from calibration.json to "flatten" the digit area
  2. binarize  : even out the lighting, then turn it into pure black/white (segments WHITE)
  3. split     : one box per digit (digit, gap, digit, gap, ...)
  4. align     : nudge each box a few pixels until it sits exactly on its digit
  5. read      : in each box, check 7 small zones (segments a-g) -> lit or not -> look up the digit

Segment names:     aaa
                  f   b
                   ggg
                  e   c
                   ddd
"""
import json
import cv2
import numpy as np

# Size of one digit box after flattening (pixels). Bigger = slower, not more accurate.
CELL_W, CELL_H = 100, 160
MARGIN = 16          # extra pixels kept around the digit strip, so each digit box can be nudged
DEFAULT_GAP = 0.43   # space between two digits, as a fraction of one digit's width (fits the mock meter page)
# Each digit box may slide this far (pixels) to sit exactly on its digit. This is what makes the
# reading tolerant of camera angle, small bumps and imperfect calibration.
MAX_DX, MAX_DY, SHIFT_STEP = 12, 12, 2

# Which segments are lit for each digit. Includes common variants
# (e.g. some meters draw 7 with the f segment, 6 without a, 9 without d).
PATTERNS = {
    'abcdef': '0', 'bc': '1', 'abdeg': '2', 'abcdg': '3', 'bcfg': '4',
    'acdfg': '5', 'acdefg': '6', 'cdefg': '6', 'abc': '7', 'abcf': '7',
    'abcdefg': '8', 'abcdfg': '9', 'abcfg': '9', '': ' ',
}

# Where to look for each segment inside one digit box, as fractions of the box:
# (x_start, x_end, y_start, y_end). The box runs from the outer edge of the left
# segments to the outer edge of the right segments, and from the top of segment a
# to the bottom of segment d. Zones sit in the MIDDLE of each segment.
ZONES = {
    'a': (0.35, 0.65, 0.02, 0.08),
    'g': (0.35, 0.65, 0.47, 0.53),
    'd': (0.35, 0.65, 0.92, 0.98),
    'f': (0.04, 0.14, 0.22, 0.36),
    'b': (0.86, 0.96, 0.22, 0.36),
    'e': (0.04, 0.14, 0.64, 0.78),
    'c': (0.86, 0.96, 0.64, 0.78),
}
ON_THRESHOLD = 0.5   # a zone is "lit" if more than half of its pixels are segment pixels


def load_calibration(path='calibration.json'):
    with open(path) as f:
        return json.load(f)


def flat_width(n_digits, gap):
    return int(round(n_digits * CELL_W + (n_digits - 1) * gap * CELL_W))


def cell_x(i, gap):
    """Left edge (in the flattened image) of digit number i (0 = leftmost), before nudging."""
    return MARGIN + int(round(i * CELL_W * (1 + gap)))


def warp(img, quad, n_digits, gap=DEFAULT_GAP):
    """Flatten the digit area. quad = 4 corners [TL, TR, BR, BL] in image pixels:
    TL = top-left corner of the FIRST digit, BR = bottom-right corner of the LAST digit
    (digit bodies only, not the decimal dot after the last digit). A small margin is kept."""
    w, h = flat_width(n_digits, gap), CELL_H
    m = MARGIN
    src = np.array(quad, dtype=np.float32)
    dst = np.array([[m, m], [m + w - 1, m], [m + w - 1, m + h - 1], [m, m + h - 1]], dtype=np.float32)
    mat = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(img, mat, (w + 2 * m, h + 2 * m), borderMode=cv2.BORDER_REPLICATE)


def segment_mask(gray, ksize, dark_digits=None):
    """Black/white image with segments = white, from a blurred grayscale image.
    Works for dark-on-light (LCD) and light-on-dark (LED), and evens out uneven lighting.
    ksize: size of the 'erase the segments' filter; must be wider than a segment is thick."""
    if dark_digits is None:
        # The majority side is the background (segments cover less area).
        _, first = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        dark_digits = first.mean() > 127
    # Estimate the background brightness everywhere by erasing the segments, then remove it.
    # Without this, a darker corner of the display makes faint unlit "ghost" segments look lit.
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    if dark_digits:
        bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, k)
        norm = 255 - cv2.divide(gray, bg, scale=255)
    else:
        bg = cv2.morphologyEx(gray, cv2.MORPH_OPEN, k)
        norm = cv2.subtract(gray, bg)
    norm = cv2.normalize(norm, None, 0, 255, cv2.NORM_MINMAX)
    _, bw = cv2.threshold(norm, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if bw.mean() > 127:                      # safety: segments are the minority
        bw = 255 - bw
    return bw


def binarize(flat):
    """Black/white version of the flattened digit strip, segments = white."""
    gray = cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY) if flat.ndim == 3 else flat
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    bw = segment_mask(gray, 41)
    return cv2.morphologyEx(bw, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))


# Pixel rectangles of the 7 zones inside one digit box, and the nudges to try
_ZPX = {k: (int(x0 * CELL_W), int(x1 * CELL_W), int(y0 * CELL_H), int(y1 * CELL_H))
        for k, (x0, x1, y0, y1) in ZONES.items()}
_DX, _DY = np.meshgrid(np.arange(-MAX_DX, MAX_DX + 1, SHIFT_STEP), np.arange(-MAX_DY, MAX_DY + 1, SHIFT_STEP))
_DX, _DY = _DX.ravel(), _DY.ravel()
_SEGS = list(ZONES)


def read_digit(ii, x0, y0=MARGIN):
    """Read one digit whose box starts at (x0, y0). ii = integral image of the black/white strip.
    The box is nudged a few pixels in every direction; the position where the 7 zones are
    clearest wins. Returns (character, confidence 0..1, fill ratios, (dx, dy))."""
    hmax, wmax = ii.shape[0] - 1, ii.shape[1] - 1
    fills = []
    for seg in _SEGS:
        zx0, zx1, zy0, zy1 = _ZPX[seg]
        xa = np.clip(x0 + zx0 + _DX, 0, wmax); xb = np.clip(x0 + zx1 + _DX, 0, wmax)
        ya = np.clip(y0 + zy0 + _DY, 0, hmax); yb = np.clip(y0 + zy1 + _DY, 0, hmax)
        total = ii[yb, xb] - ii[ya, xb] - ii[yb, xa] + ii[ya, xa]
        fills.append(total / float((zx1 - zx0) * (zy1 - zy0)))
    fills = np.array(fills)                                    # 7 zones x all nudges
    confs = np.minimum(1.0, np.abs(fills - ON_THRESHOLD) / 0.35)
    # Clear zones are good; zones sitting on lit segments are better (a segment must never be
    # "explained away" by sliding off it); and small nudges are preferred.
    score = confs.sum(0) + 0.5 * fills.sum(0) - 0.004 * (np.abs(_DX) + np.abs(_DY))
    j = int(np.argmax(score))
    f = fills[:, j]
    lit = [seg for seg, v in zip(_SEGS, f) if v > ON_THRESHOLD]
    char = PATTERNS.get(''.join(sorted(lit)), '?')   # '?' = not a valid digit (e.g. caught mid-change)
    return (char, float(confs[:, j].min()), {seg: round(float(v), 2) for seg, v in zip(_SEGS, f)},
            (int(_DX[j]), int(_DY[j])))


def read_display(img, calib, refine=True):
    """Read the whole display. Returns a dict:
       text ('01239.8'), value (1239.8 or None), confidence 0..1, per-digit confidences,
       plus images for debugging."""
    n, dec = calib['digits'], calib['decimals']
    gap = calib.get('gap', DEFAULT_GAP)
    flat = warp(img, calib['quad'], n, gap)
    bw = binarize(flat)
    ii = cv2.integral(bw).astype(np.float64) / 255.0
    chars, confs, fills, shifts = [], [], [], []
    for i in range(n):
        ch, cf, fl, sh = read_digit(ii, cell_x(i, gap))
        chars.append(ch); confs.append(cf); fills.append(fl); shifts.append(sh)
    raw = ''.join(chars)
    text = raw[:n - dec] + '.' + raw[n - dec:] if dec else raw
    value = None
    # Valid only if every digit was recognised. A blank digit counts as a misread, unless the
    # calibration says this meter hides its leading zeros ("leading_blanks": true), and even
    # then blanks may only appear at the LEFT.
    stripped = raw.lstrip(' ') if calib.get('leading_blanks') else raw
    if '?' not in raw and stripped and ' ' not in stripped:
        value = int(stripped) / (10 ** dec)
    return {
        'text': text, 'value': value, 'confidence': round(min(confs), 3),
        'digit_conf': [round(c, 3) for c in confs], 'fills': fills, 'shifts': shifts,
        'flat': flat, 'bw': bw, 'gap': gap, 'quad': [list(map(float, p)) for p in calib['quad']],
    }


def debug_image(result):
    """Picture of what the OCR saw: the black/white digits, the 7 zones per digit
    (green = lit, grey = unlit), and the character it read above each digit."""
    bw = cv2.cvtColor(result['bw'], cv2.COLOR_GRAY2BGR)
    h = bw.shape[0]
    out = np.zeros((h + 40, bw.shape[1], 3), np.uint8)
    out[40:] = bw
    gap = result['gap']
    for i, fl in enumerate(result['fills']):
        dx, dy = result['shifts'][i]
        x, y = cell_x(i, gap) + dx, 40 + MARGIN + dy
        cv2.rectangle(out, (x, y), (x + CELL_W - 1, y + CELL_H - 1), (255, 120, 0), 1)   # digit box (blue)
        for seg, (zx0, zx1, zy0, zy1) in _ZPX.items():
            colour = (0, 200, 0) if fl[seg] > ON_THRESHOLD else (120, 120, 120)
            cv2.rectangle(out, (x + zx0, y + zy0), (x + zx1, y + zy1), colour, 2)
        ch = result['text'].replace('.', '')[i]
        cv2.putText(out, ch, (cell_x(i, gap) + 38, 30), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 220, 255), 2)
    return out
