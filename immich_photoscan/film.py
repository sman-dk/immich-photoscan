"""Slides and film: find the frames, place a high-resolution scan, and remove dust with the infrared image."""
import math

import cv2
import numpy as np

from . import config, imaging

MARGIN = 1.5  # mm scanned around each frame
MAX_PIXELS = 170e6


def brighten(img):
    """Film comes out of the scanner with linear light values, which look far too dark. 16 bits only."""
    x = np.linspace(0, 1, 65536)
    y = np.where(x <= 0.0031308, 12.92 * x, 1.055 * x ** (1 / 2.4) - 0.055)
    lut = np.round(y * 65535).astype(np.uint16)
    return lut[img]


# ---------- find the frames ----------
def detect(img, px):
    """Frames lit from behind and surrounded by a dark mount or holder. px = pixels per mm in img."""
    g = cv2.GaussianBlur(img.max(axis=2), (0, 0), max(0.6, 0.1 * px))
    H, W = g.shape
    low, high = np.percentile(g, (2, 99.5))
    if high - low < 15:
        return []
    mask = (g > low + max(6, 0.06 * (high - low))).astype(np.uint8)
    k = lambda mm: np.ones((max(3, round(mm * px) | 1),) * 2, np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k(1.2))
    out = []
    for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        # RETR_EXTERNAL would hide frames inside a lit surface, so those are found below
        out += _frame(c, g, px, high, W, H)
    lit = [c for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0] if _touches(c, W, H)]
    if lit:  # mounted slides directly on the glass: the mounts are dark islands in the light
        surface = cv2.drawContours(np.zeros_like(mask), lit, -1, 1, -1)
        for c in cv2.findContours(cv2.bitwise_and(surface, 1 - mask), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            inner = cv2.bitwise_and(cv2.drawContours(np.zeros_like(mask), [c], -1, 1, -1), mask)
            for d in cv2.findContours(inner, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
                out += _frame(d, g, px, high, W, H)
    out.sort(key=lambda b: b["cy"])
    rows = []
    for b in out:
        if rows and b["cy"] - rows[-1][0]["cy"] < 0.5 * min(b["h"], rows[-1][0]["h"]):
            rows[-1].append(b)
        else:
            rows.append([b])
    return [b for r in rows for b in sorted(r, key=lambda b: b["cx"])]


def _touches(c, W, H):
    x, y, w, h = cv2.boundingRect(c)
    return x <= 2 or y <= 2 or x + w >= W - 2 or y + h >= H - 2


def _frame(c, g, px, high, W, H):
    cx, cy, w, h, a = imaging._rect(c)
    short, long = min(w, h) / px, max(w, h) / px
    if short < 9 or short > 130 or long > 260 or cv2.contourArea(c) < 0.6 * w * h or _touches(c, W, H):
        return []
    m = cv2.erode(cv2.drawContours(np.zeros(g.shape, np.uint8), [c], -1, 1, -1), np.ones((max(3, round(px)) | 1,) * 2, np.uint8))
    v = g[m > 0]
    if not v.size or np.percentile(v, 3) > 0.93 * high:
        return []  # only light: an empty place in the holder, or the calibration window
    n = round(long / 38) if 18 < short < 28 and long > 55 else 1  # a strip of 35 mm film without visible gaps
    r, edge, out = math.radians(a), 0.25 * px, []
    for i in range(n):
        d = ((i + 0.5) / n - 0.5) * max(w, h)
        dx, dy = (d, 0) if w >= h else (0, d)
        bw, bh = (w / n, h) if w >= h else (w, h / n)
        out.append(dict(cx=cx + dx * math.cos(r) - dy * math.sin(r), cy=cy + dx * math.sin(r) + dy * math.cos(r),
                        w=bw - 2 * edge, h=bh - 2 * edge, angle=0.0 if abs(a) < 0.05 else a))
    return out


# ---------- scan one frame ----------
def bounds(box):
    a = math.radians(box["angle"])
    w = abs(box["w"] * math.cos(a)) + abs(box["h"] * math.sin(a))
    h = abs(box["w"] * math.sin(a)) + abs(box["h"] * math.cos(a))
    return [box["cx"] - w / 2, box["cy"] - h / 2, box["cx"] + w / 2, box["cy"] + h / 2]


def region(box, W, H, dpi):
    """The part of the preview to scan, in preview pixels: whole pixels with a margin around the frame."""
    m = MARGIN / 25.4 * dpi
    l, t, r, b = bounds(box)
    return max(0, math.floor(l - m)), max(0, math.floor(t - m)), min(W, math.ceil(r + m)), min(H, math.ceil(b + m))


def on_glass(r, W, H, dpi, flip):
    """(left, top, width, height) in mm as the scanner sees it."""
    l, t, x, y = (W - r[2], H - r[3], W - r[0], H - r[1]) if flip else r
    return tuple(v * 25.4 / dpi for v in (l, t, x - l, y - t))


def _gray(img):
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return cv2.convertScaleAbs(g, alpha=255 / 65535) if g.dtype == np.uint16 else g


def place(preview, box, r, img):
    """Where the frame is on the new scan. The scanner can be a little off, so the picture itself decides."""
    fx, fy = img.shape[1] / (r[2] - r[0]), img.shape[0] / (r[3] - r[1])
    dx = dy = 0.0
    l, t, x, y = bounds(box)
    l, t, x, y = max(r[0], round(l)), max(r[1], round(t)), min(r[2], round(x)), min(r[3], round(y))
    small = _gray(cv2.resize(img, (r[2] - r[0], r[3] - r[1]), interpolation=cv2.INTER_AREA))
    want = _gray(preview[t:y, l:x])
    if min(want.shape) >= 16 and want.std() > 2:
        m = cv2.matchTemplate(small, want, cv2.TM_CCOEFF_NORMED)
        _, score, _, (mx, my) = cv2.minMaxLoc(m)
        if score > 0.7:
            dx, dy = mx - (l - r[0]), my - (t - r[1])
    f = (fx + fy) / 2
    return {**box, "cx": (box["cx"] - r[0] + dx) * fx, "cy": (box["cy"] - r[1] + dy) * fy, "w": box["w"] * f, "h": box["h"] * f}


# ---------- dust ----------
def dust_path(scan_id):
    return config.RAW / f"scan-{scan_id:06d}.dust.png"


def dust_mask(ir, img, dpi):
    """255 where dust or scratches block the infrared light. None if the film itself blocks it.

    Colour film lets infrared through, whatever the picture shows. Kodachrome and black-and-white film do not.
    ir: gray infrared scan of the same area as img (colour). dpi belongs to ir."""
    h, w = ir.shape
    mm = dpi / 25.4
    lin = np.log(np.maximum(cv2.GaussianBlur(ir.astype(np.float32), (0, 0), max(0.7, dpi / 2400)), 30) / 65535)
    red = cv2.resize(img[..., 2], (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / np.iinfo(img.dtype).max
    red = np.log(np.maximum(cv2.GaussianBlur(red, (0, 0), max(0.7, dpi / 2400)), 2e-3))
    top = np.percentile(lin, 90)
    q = round(2 * mm) | 1  # with room around it, so the window does not grow together with the edge of the image
    window = cv2.morphologyEx(cv2.copyMakeBorder((lin > top - 1.6).astype(np.uint8), q, q, q, q, cv2.BORDER_CONSTANT, value=0), cv2.MORPH_CLOSE, np.ones((q, q), np.uint8))[q:-q, q:-q]
    k = np.ones((round(0.7 * mm) | 1,) * 2, np.uint8)
    window = cv2.erode(window, np.ones((round(0.5 * mm) | 1,) * 2, np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0)
    if window.mean() < 0.1:
        return None
    dx, dy = _offset(lin, red, mm)
    if dx or dy:
        M = np.float32([[1, 0, dx], [0, 1, dy]])
        lin = cv2.warpAffine(lin, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
        window = cv2.erode(cv2.warpAffine(window, M, (w, h)), np.ones((3, 3), np.uint8))
    on = window > 0
    # A little of the picture leaks into the infrared image. Measure how much on the larger shapes, and subtract it.
    f = min(1, 10 / mm)  # 10 pixels per mm are plenty for this
    tiny = lambda x: cv2.resize(np.where(on, x, np.median(x[on][::97])).astype(np.float32), None, fx=f, fy=f, interpolation=cv2.INTER_AREA)  # without the mount
    wide = lambda x: cv2.GaussianBlur(tiny(x), (0, 0), 0.5 * mm * f) - cv2.GaussianBlur(tiny(x), (0, 0), 3 * mm * f)
    far = cv2.resize(window.astype(np.float32), None, fx=f, fy=f, interpolation=cv2.INTER_AREA) > 0.99
    if far.sum() < 100:
        return None
    a, b = (wide(cv2.morphologyEx(x, cv2.MORPH_CLOSE, k))[far] for x in (lin, red))  # without the dust itself, which is on both
    leak = float(np.clip((a * b).sum() / max(1e-9, (b * b).sum()), 0, 1))
    if leak > 0.35:
        return None  # the picture is in the infrared image too
    lin = lin - leak * red
    hole = cv2.blur(cv2.morphologyEx(lin, cv2.MORPH_CLOSE, k), (round(0.5 * mm) | 1,) * 2) - lin
    noise = 1.4826 * float(np.median(np.abs(hole[on] - np.median(hole[on]))))
    hole -= float(np.median(hole[on]))
    thr = max(0.09, 6 * noise)
    weak = ((hole > thr / 2) & on).astype(np.uint8)
    _, lab = cv2.connectedComponents(weak, connectivity=8)
    keep = np.zeros(lab.max() + 1, bool)
    keep[np.unique(lab[(hole > thr) & on])] = True
    keep[0] = False
    mask = keep[lab].astype(np.uint8) * 255
    if (mask[on] > 0).mean() > 0.06:
        return None
    r = max(1, round(dpi / 1600))
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2))
    return cv2.resize(mask, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST)


def _offset(ir, red, mm):
    """Infrared is a separate pass, so it can be shifted a little. The edges of the mount and the dust are on both."""
    edges = lambda x: cv2.GaussianBlur(cv2.magnitude(cv2.Sobel(x, cv2.CV_32F, 1, 0), cv2.Sobel(x, cv2.CV_32F, 0, 1)), (0, 0), 1)
    m = round(0.5 * mm)
    a, b = np.minimum(edges(ir), 1), np.minimum(edges(red), 1)
    if min(a.shape) < 8 * m:
        return 0, 0
    r = cv2.matchTemplate(b, a[m:-m, m:-m], cv2.TM_CCOEFF_NORMED)
    _, best, _, (x, y) = cv2.minMaxLoc(r)
    return (x - m, y - m) if best > 0.25 and best > r[m, m] + 0.004 else (0, 0)


def clean(img, mask):
    """Fill in the dust from its surroundings, one small area at a time."""
    if mask.shape != img.shape[:2]:
        mask = (cv2.resize(mask, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_AREA) > 40).astype(np.uint8) * 255
    out, (H, W), n, pad = img.copy(), mask.shape, 384, 24
    for y in range(0, H, n):
        for x in range(0, W, n):
            if not mask[y:y + n, x:x + n].any():
                continue
            t, l = max(0, y - pad), max(0, x - pad)
            part, m = img[t:y + n + pad, l:x + n + pad], mask[t:y + n + pad, l:x + n + pad]
            new = cv2.merge([cv2.inpaint(c, m, 3, cv2.INPAINT_TELEA) for c in cv2.split(part)])
            out[y:y + n, x:x + n] = new[y - t:y - t + n, x - l:x - l + n]
    return out
