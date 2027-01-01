"""Cropping, rotation, colours, face-based orientation and duplicates.

A box is {cx, cy, w, h, angle} in raw scan pixels. angle is degrees clockwise.
quarter is the number of clockwise quarter turns after extraction.
"""
import hashlib
import json
import math
import threading
from functools import lru_cache
from itertools import product
from pathlib import Path

import cv2
import numpy as np

from . import config, db
from .i18n import tr

PREVIEW = 2400
ADJ = {"auto": 0, "shadows": 0, "brightness": 0, "contrast": 0, "saturation": 0, "warmth": 0}


def read(path, deep=False):
    """8 bits per colour, or the file's own bit depth with deep."""
    img = cv2.imread(str(path), cv2.IMREAD_COLOR | (cv2.IMREAD_ANYDEPTH if deep else 0))
    if img is None:
        raise ValueError(tr("Cannot read {name}", name=Path(path).name))
    return img


def shrink(img, size):
    s = size / max(img.shape[:2])
    if s >= 1:
        return img
    return cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)


# ---------- find photos ----------
def _rect(contour):
    (cx, cy), (w, h), a = cv2.minAreaRect(contour)
    while a > 45:
        a, w, h = a - 90, h, w
    while a <= -45:
        a, w, h = a + 90, h, w
    return [cx, cy, w, h, a]


def _split(mask, min_area):
    """Separate photos that only just touch, by gradual erosion."""
    for k in range(5, int(min(mask.shape) * 0.08), 6):
        er = cv2.erode(mask, np.ones((k, k), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0)
        cs = [c for c in cv2.findContours(er, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0] if cv2.contourArea(c) > min_area]
        if len(cs) >= 2:
            out = []
            for c in cs:
                r = _rect(c)
                out.append([r[0], r[1], r[2] + k - 1, r[3] + k - 1, r[4]])
            return out
    return None


def _cut(mask, lab, min_area, depth=0):
    """Separate two photos lying right up against each other, together forming e.g. an L.

    The cut goes where both pieces become rectangles. It must also follow a visible edge,
    because a single photo with a very pale area can have the same outline."""
    c = max(cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=cv2.contourArea)
    area = cv2.contourArea(c)
    # Directions: the long straight pieces of the outline itself
    p = cv2.approxPolyDP(c, 6, True)[:, 0].astype(float)
    d = np.roll(p, -1, axis=0) - p
    size = np.hypot(*d.T)
    turns = {round(((math.degrees(math.atan2(d[i][1], d[i][0])) + 45) % 90 - 45) * 2) / 2 for i in np.argsort(-size)[:6]}
    h, w = mask.shape
    best = None
    for t in turns:
        side = int(math.hypot(h, w)) + 4
        M = cv2.getRotationMatrix2D((w / 2, h / 2), t, 1)
        M[:, 2] += side / 2 - w / 2, side / 2 - h / 2
        m = cv2.warpAffine(mask, M, (side, side), flags=cv2.INTER_NEAREST)
        for flip in (False, True):
            v = m.T if flip else m
            on = v > 0
            n = on.sum(axis=0)
            jump = np.abs(n[8:] - n[:-8])  # two photos can only meet where the outline jumps
            found = np.flatnonzero(jump > 0.08 * n.max()) + 4
            for x in found[::2]:
                parts = [on[:, :x], on[:, x:]]
                if min(q.sum() for q in parts) < min_area:
                    continue
                box = 0
                for q in parts:
                    ys, xs = np.nonzero(q)
                    k = slice(None, None, 7)
                    # Trimmed limits: a shadow or an uneven corner must not decide this
                    box += np.ptp(np.percentile(ys[k], (0.3, 99.7))) * np.ptp(np.percentile(xs[k], (0.3, 99.7)))
                fill = area / max(1.0, box)
                if best is None or fill > best[0]:
                    best = (fill, M, side, flip, int(x))
    if best is None or best[0] < 0.93:
        return None
    _, M, side, flip, x = best
    pic = cv2.warpAffine(lab.astype(np.float32), M, (side, side), flags=cv2.INTER_LINEAR)
    m = cv2.warpAffine(mask, M, (side, side), flags=cv2.INTER_NEAREST)
    if flip:
        pic, m = pic.swapaxes(0, 1), m.T.copy()
    near = slice(max(0, x - 9), x + 10)
    touch = (m[:, near] > 0).all(axis=1)
    if not touch.any():
        return None
    g = np.abs(np.diff(pic[touch][:, near], n=1, axis=1)).max(axis=2)
    line = int(np.median(g, axis=0).argmax())
    if (g[:, max(0, line - 2):line + 3].max(axis=1) > 6).mean() < 0.75:
        return None
    x = near.start + line + 1
    out = []
    back = cv2.invertAffineTransform(M)
    for keep in (slice(0, x), slice(x, None)):
        q = np.zeros_like(m)
        q[:, keep] = m[:, keep]
        q = cv2.morphologyEx(q, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))  # the cut easily leaves a thin strip of the neighbour
        q = cv2.warpAffine(q.T.copy() if flip else q, back, (w, h), flags=cv2.INTER_NEAREST)
        cs = cv2.findContours(q, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        c = max(cs, key=cv2.contourArea, default=None)
        if c is None or cv2.contourArea(c) < min_area:
            return None
        r = _rect(c)
        more = _cut(q, lab, min_area, depth + 1) if depth < 3 and cv2.contourArea(c) < 0.88 * r[2] * r[3] else None
        out += more or [r]
    return out


def _poly(r, grow=0):
    return cv2.boxPoints(((r[0], r[1]), (max(1, r[2] + 2 * grow), max(1, r[3] + 2 * grow)), r[4]))


def _ragged(mask, u, r, other):
    """Is the edge facing the neighbour ragged? A physical photo edge is straight; a dark subject rarely is."""
    t = math.radians(u[4])
    dx, dy = other[0] - r[0], other[1] - r[1]
    along, across = dx * math.cos(t) + dy * math.sin(t), -dx * math.sin(t) + dy * math.cos(t)
    m = extract(mask, dict(cx=r[0], cy=r[1], w=r[2] + 4, h=r[3] + 4, angle=r[4])) > 0
    if abs(across) > abs(along):
        m, along = m.T, across
    m = m[:, ::-1] if along > 0 else m
    m = m[int(len(m) * 0.05):int(len(m) * 0.95)]  # corners do not count
    first = np.where(m.any(axis=1), m.argmax(axis=1), m.shape[1])
    lo, hi = np.percentile(first, (10, 85))
    return hi - lo > max(4, 0.01 * max(u[2:4]))


def _belong_together(a, b, rects, content, mask, dark):
    """Are two frames pieces of the same photo? Requires a shared rectangle and either
    picture content between them or ragged edges on both sides.
    On a light lid shadows look like content, so there only the edges count."""
    u = _rect(np.concatenate([_poly(a), _poly(b)]))
    if a[2] * a[3] + b[2] * b[3] < 0.7 * u[2] * u[3]:
        return None
    if _ragged(mask, u, a, b) and _ragged(mask, u, b, a):
        return u
    if not dark:
        return None
    for margin in (4, 1):  # keep clear of the photo edges when there is room
        gap = cv2.fillConvexPoly(np.zeros_like(content), _poly(u, -margin).round().astype(np.int32), 1)
        for r in rects:
            cv2.fillConvexPoly(gap, _poly(r, margin).round().astype(np.int32), 0)
        if gap.sum() > min(a[2], a[3], b[2], b[3]):
            return u if content[gap > 0].mean() > 0.06 else None
    return None


def background(lab):
    """The lid's colour, noise, and whether it is black."""
    h, w = lab.shape[:2]
    e = max(4, int(min(h, w) * 0.08))
    edge = np.concatenate([a.reshape(-1, 3) for a in (lab[:e:2, ::2], lab[-e::2, ::2], lab[::2, :e:2], lab[::2, -e::2])])
    # The background is the most frequent colour along the edge, even when a photo lies right in the corner.
    keys = (edge // 12) @ np.array([10000, 100, 1])
    vals, counts = np.unique(keys, return_counts=True)
    core = np.median(edge[keys == vals[counts.argmax()]], axis=0)
    near = edge[np.abs(edge - core).max(axis=1) < 16]
    bg = np.median(near, axis=0)
    # Median rather than spread, so metal edges and reflections do not raise the threshold
    noise = max(0.7, 1.4826 * float(np.median(np.abs(near - bg), axis=0).max()))
    dark = bg[0] < 70  # black lid: no shadows, so dark parts of photos can be told apart with a low threshold
    return bg, noise, dark


def _frame(lab, bg, thr):
    """The scanner's own edge along the left side: (lowest, highest) colour per depth, or None.

    The edge looks the same all the way down, and photos do not. So find the largest group of
    similar rows spread along the side. At their inner end they must show the lid."""
    n, depth = len(lab), int(lab.shape[1] * 0.12)
    rows = np.linspace(0, n - 1, min(n, 240)).astype(int)
    v = lab[rows, :depth]
    lid = np.abs(v - bg).max(axis=2) <= thr
    ok = lid[:, -max(3, depth // 4):].mean(axis=1) > 0.9
    if ok.sum() < 20 or (lid[ok].mean(axis=1) > 0.985).mean() > 0.5:
        return None
    v = v[ok]
    # The edge may be slightly slanted, so rows may shift a few pixels against each other
    reach = 4
    mid = v[:, reach:-reach]
    differ = np.min([[(np.abs(mid - x[reach + d:depth - reach + d]).max(axis=2) > 14).mean(axis=1) for x in v[::2]] for d in range(-reach, reach + 1, 2)], axis=0)
    like = differ < 0.15
    group = like[like.sum(axis=1).argmax()]
    if group.sum() < 0.12 * len(rows) or np.ptp(rows[ok][group]) < 0.4 * n:
        return None
    g = v[group]
    end = np.flatnonzero(np.abs(np.median(g, axis=0) - bg).max(axis=1) > thr)
    if not len(end):
        return None
    end = min(depth, int(end.max()) + 4)
    lo, hi = np.percentile(g[:, :end], (3, 97), axis=0)
    # The edge is rarely quite parallel with the image
    k = np.ones((5, 1), np.uint8)
    return cv2.erode(lo.astype(np.float32), k, borderType=cv2.BORDER_REPLICATE), cv2.dilate(hi.astype(np.float32), k, borderType=cv2.BORDER_REPLICATE)


class Backdrop:
    """Everything on the scan that is not a photo: the lid and the scanner's own edges."""

    def __init__(self, img):
        small = shrink(img, 1200)
        self.scale = small.shape[1] / img.shape[1]
        self.lab = lab = cv2.cvtColor(cv2.GaussianBlur(small, (3, 3), 0), cv2.COLOR_BGR2LAB).astype(np.int16)
        bg, self.noise, self.dark = background(lab)
        self.thr = float(np.clip(5 * self.noise, 5 if self.dark else 9, 20))
        dev = np.abs(lab - bg).max(axis=2).astype(np.float32)
        self.frame = np.zeros(dev.shape, np.uint8)  # 255 = the scanner's edge
        turn = {"L": lambda a: a, "R": lambda a: a[:, ::-1], "T": lambda a: a.swapaxes(0, 1), "B": lambda a: a[::-1].swapaxes(0, 1)}
        for view in turn.values():
            v = view(lab)
            if f := _frame(v, bg, self.thr):
                lo, hi = f
                z = v[:, :len(lo)]
                off = np.maximum(np.maximum(lo[None] - z, z - hi[None]), 0).max(axis=2)
                view(dev)[:, :len(lo)] = np.minimum(view(dev)[:, :len(lo)], off)  # view is a slice of dev, not a copy
                view(self.frame)[:, :len(lo)] = 255
        self.dev = dev  # distance to the background


def detect(img):
    H, W = img.shape[:2]
    back = Backdrop(img)
    s, dev, dark = back.scale, back.dev, back.dark
    h, w = dev.shape
    mask = (dev > back.thr).astype(np.uint8) * 255
    content = (dev > max(4, 4 * back.noise)).astype(np.uint8)
    first = mask
    k = 5 if dark else 9
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    cs = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    filled = cv2.drawContours(np.zeros_like(mask), cs, -1, 255, -1)
    filled = cv2.morphologyEx(filled, cv2.MORPH_OPEN, np.ones((11, 11), np.uint8))
    min_area = 0.012 * h * w
    rects, apart = [], set()
    for c in sorted(cv2.findContours(filled, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0], key=cv2.contourArea, reverse=True)[:30]:
        area = cv2.contourArea(c)
        if area < min_area / 5:
            continue
        r = _rect(c)
        if min(r[2:4]) < 0.03 * min(h, w) and max(r[2:4]) > 0.5 * max(h, w):
            continue  # the scanner's own edge
        parts = None
        if area > min_area and area / max(1, r[2] * r[3]) < 0.88:
            alone = cv2.drawContours(np.zeros_like(mask), [c], -1, 255, -1)
            parts = _cut(alone, back.lab, min_area) or _split(alone, min_area)
        if parts:
            apart.update(map(tuple, parts))
        rects += parts or [r]
    merged = True
    while merged:
        merged = False
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                if tuple(rects[i]) in apart and tuple(rects[j]) in apart:
                    continue
                if u := _belong_together(rects[i], rects[j], rects, content, first, dark):
                    rects = [r for k, r in enumerate(rects) if k not in (i, j)] + [u]
                    merged = True
                    break
            if merged:
                break
    rects = [r for r in rects if r[2] * r[3] >= min_area]
    out = []
    for cx, cy, rw, rh, a in rects:
        if min(rw, rh) < 0.05 * min(h, w) or max(rw, rh) / min(rw, rh) > 8:
            continue
        box = dict(cx=cx / s, cy=cy / s, w=rw / s, h=rh / s, angle=a)
        new = snap(img, box, back) or {**box, "w": box["w"] - 3 / s, "h": box["h"] - 3 / s}
        out.append({**new, "angle": 0.0 if abs(new["angle"]) < 0.05 else new["angle"]})
    if not out:
        return [dict(cx=W / 2, cy=H / 2, w=float(W), h=float(H), angle=0.0)]
    # Reading order: rows from the top, then left to right
    out.sort(key=lambda b: b["cy"])
    rows, cur = [], [out[0]]
    for b in out[1:]:
        if b["cy"] - cur[0]["cy"] < 0.5 * min(b["h"], cur[0]["h"]):
            cur.append(b)
        else:
            rows.append(cur)
            cur = [b]
    rows.append(cur)
    return [b for r in rows for b in sorted(r, key=lambda b: b["cx"])]


# ---------- the frame and the edge of the scan ----------
FILL = {"white": 255, "black": 0}
SLACK = 3  # this few pixels outside the scan are simply extended; it cannot be seen


def _corners(w, h):
    return np.array([[-w, -h], [w, -h], [w, h], [-w, h]], float) / 2


def _page(box, W, H):
    """The corners of the scan seen from the centre of the frame and rotated with it."""
    a = math.radians(box["angle"])
    p = np.array([[0, 0], [W, 0], [W, H], [0, H]], float) - (box["cx"], box["cy"])
    return p @ np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])


def _moved(box, l, t, r, b):
    """The frame with new sides, measured from its old centre."""
    a, x, y = math.radians(box["angle"]), (l + r) / 2, (t + b) / 2
    return {**box, "cx": float(box["cx"] + x * math.cos(a) - y * math.sin(a)), "cy": float(box["cy"] + x * math.sin(a) + y * math.cos(a)), "w": float(r - l), "h": float(b - t)}


def fit_page(box, W, H):
    """Pull the frame in until all four sides touch the scan. Nothing scanned is lost. None if it is entirely outside.

    Same calculation as fit() in static/editor.js."""
    p = list(_page(box, W, H))
    w, h = box["w"] / 2, box["h"] / 2
    for ax, lim, sign in ((0, w, 1), (0, w, -1), (1, h, 1), (1, h, -1)):  # clip the scan to the frame
        out = []
        for i, q in enumerate(p):
            o = p[i - 1]
            dq, do = lim - sign * q[ax], lim - sign * o[ax]
            if (dq >= 0) != (do >= 0):
                out.append(o + (q - o) * do / (do - dq))
            if dq >= 0:
                out.append(q)
        p = out
        if not p:
            return None
    (l, t), (r, b) = np.min(p, axis=0), np.max(p, axis=0)
    if max(l + w, w - r, t + h, h - b) < 0.01:
        return box
    return _moved(box, l, t, r, b) if min(r - l, b - t) >= 20 else None


def _over(box, W, H):
    """For each of the four edges of the scan: (direction out from the frame, how far the frame's outermost corner sticks out)."""
    a = math.radians(box["angle"])
    for nx, ny, d in ((-1, 0, box["cx"]), (1, 0, W - box["cx"]), (0, -1, box["cy"]), (0, 1, H - box["cy"])):
        u, v = nx * math.cos(a) + ny * math.sin(a), -nx * math.sin(a) + ny * math.cos(a)
        yield u, v, abs(u) * box["w"] / 2 + abs(v) * box["h"] / 2 - d


def has_empty(box, W, H):
    return any(o > SLACK for *_, o in _over(box, W, H))


def cut_empty(box, W, H):
    """Largest frame at the same angle without empty corners."""
    over = [(u, v, o) for u, v, o in _over(box, W, H) if o > 0]
    w, h = box["w"] / 2, box["h"] / 2

    def sides(split):  # split: how much of each corner is taken from the vertical side
        d = dict(L=0.0, R=0.0, T=0.0, B=0.0)
        for (u, v, o), s in zip(over, split):
            s = 0.0 if abs(u) < 1e-6 else 1.0 if abs(v) < 1e-6 else s
            if s > 0:
                k = "R" if u > 0 else "L"
                d[k] = max(d[k], s * o / abs(u))
            if s < 1:
                k = "B" if v > 0 else "T"
                d[k] = max(d[k], (1 - s) * o / abs(v))
        return d

    def area(split):
        d = sides(split)
        return max(0.0, 2 * w - d["L"] - d["R"]) * max(0.0, 2 * h - d["T"] - d["B"])

    best = max(product((0.0, 1.0), repeat=len(over)), key=area)
    for _ in range(4):
        for i in range(len(over)):
            best = max((best[:i] + (float(s),) + best[i + 1:] for s in (best[i], *np.linspace(0, 1, 101))), key=area)
    d = sides(best)
    l, t, r, b = -w + d["L"], -h + d["T"], w - d["R"], h - d["B"]
    return _moved(box, l, t, r, b) if min(r - l, b - t) >= 20 else None


def page_outline(p, W, H):
    """The corners of the scan as fractions of the finished photo, or None when there are no empty corners."""
    if not has_empty(p["box"], W, H):
        return None
    q = _page(p["box"], W, H) / (p["box"]["w"], p["box"]["h"])
    for _ in range(p["quarter"] % 4):
        q = np.stack([-q[:, 1], q[:, 0]], axis=1)
    return (q + 0.5).tolist()


def _photo_mask(shape, outline):
    """255 where something was scanned, and 0 in the empty corners."""
    h, w = shape[:2]
    m = np.zeros((h, w), np.uint8)
    cv2.fillConvexPoly(m, np.round((np.array(outline) * (w, h) - 0.5) * 16).astype(np.int32), 255, cv2.LINE_AA, 4)
    return m


def _paint(img, mask, fill):
    """Paint the empty corners. Done after the colours, so white stays white."""
    y, x = np.nonzero(mask < 255)
    k = mask[y, x, None].astype(np.float32) / 255
    top = np.iinfo(img.dtype).max
    img = img.copy()
    img[y, x] = np.round(img[y, x] * k + FILL[fill] / 255 * top * (1 - k)).astype(img.dtype)
    return img


def fill_color():
    return db.setting("fill", "white")


# ---------- extraction and colours ----------
def extract(img, box, quarter=0, scale=1.0, outside=None):
    """outside: value outside the scan; otherwise the edge is repeated."""
    border = dict(borderType=cv2.BORDER_REPLICATE) if outside is None else dict(borderType=cv2.BORDER_CONSTANT, value=outside)
    cx, cy, w, h = (box[k] * scale for k in ("cx", "cy", "w", "h"))
    a, ow, oh = box["angle"], max(1, round(w)), max(1, round(h))
    if abs(a) < 0.02:  # no resampling when the photo is straight
        x, y = round(cx - w / 2), round(cy - h / 2)
        H, W = img.shape[:2]
        pad = (max(0, -y), max(0, y + oh - H), max(0, -x), max(0, x + ow - W))
        out = img[max(0, y):min(H, y + oh), max(0, x):min(W, x + ow)]
        if not out.size:
            raise ValueError(tr("The frame is outside the scan."))
        if any(pad):
            out = cv2.copyMakeBorder(out, *pad, **border)
    else:
        r = math.radians(a)
        c, s = math.cos(r), math.sin(r)
        # inverse mapping: pixel in the extract -> pixel in the scan
        M = np.array([[c, -s, cx - c * (ow - 1) / 2 + s * (oh - 1) / 2],
                      [s, c, cy - s * (ow - 1) / 2 - c * (oh - 1) / 2]])
        out = cv2.warpAffine(img, M, (ow, oh), flags=(cv2.INTER_CUBIC if outside is None else cv2.INTER_LINEAR) | cv2.WARP_INVERSE_MAP, borderMode=border["borderType"], borderValue=border.get("value", 0))
    return np.ascontiguousarray(np.rot90(out, -quarter)) if quarter % 4 else out


def auto_levels(img, mask=None):
    """Darkest and lightest level per colour (B, G, R) on a 0-255 scale."""
    probe, top = shrink(img, 512), 65535 if img.dtype == np.uint16 else 255
    if mask is not None:  # empty corners are not part of the photo
        probe = probe[cv2.resize(mask, probe.shape[1::-1], interpolation=cv2.INTER_AREA) == 255]
        if not len(probe):
            return [[0.0, 255.0]] * 3
    return [[float(v) * 255 / top for v in np.percentile(probe[..., i], (0.5, 99.5))] for i in range(3)]


def adjust(img, adj, mask=None):
    """If this calculation changes, recolor() in static/big.js must follow."""
    a = {**ADJ, **(adj or {})}
    a.pop("dust", None)
    if not any(a.values()):
        return img
    levels = 65536 if img.dtype == np.uint16 else 256
    x = np.linspace(0, 255, levels, dtype=np.float32)
    luts = [x.copy() for _ in range(3)]
    if a["auto"]:
        t = a["auto"] / 100
        for i, (lo, hi) in enumerate(auto_levels(img, mask)):
            if hi - lo > 20:
                luts[i] = (1 - t) * x + t * (x - lo) * 255 / (hi - lo)
    warm = a["warmth"] / 100 * 0.25
    for i, g in enumerate((1 - warm, 1.0, 1 + warm)):  # B, G, R
        v = np.clip(luts[i] * g, 0, 255) / 255
        v = v ** (2 ** (-a["brightness"] / 100))
        # Only lifts the dark tones; black, midtones and highlights stay almost where they are
        v = v + a["shadows"] / 100 * (3.0 if a["shadows"] > 0 else 0.9) * v * (1 - v) ** 3
        k = 1 + a["contrast"] / 100 * (0.8 if a["contrast"] > 0 else 0.6)
        luts[i] = np.clip((v - 0.5) * k + 0.5, 0, 1) * (levels - 1)
    if levels == 256:
        img = cv2.LUT(img, np.stack(luts, axis=1).round().astype(np.uint8).reshape(1, 256, 3))
    else:
        img = np.stack([luts[i].round().astype(np.uint16)[img[..., i]] for i in range(3)], axis=2)
    if a["saturation"]:
        gray = cv2.cvtColor(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        k = 1 + a["saturation"] / 100
        img = cv2.addWeighted(img, k, gray, 1 - k, 0)
    return img


# ---------- edges: straighten and trim ----------
def _line(pos, depth, tol):
    """Robust straight line through edge points. Returns a mask of the points lying on it."""
    n = len(pos)
    if n < 12:
        return None
    rng = np.random.default_rng(0)
    i, j = rng.integers(0, n, (2, 400))
    ok = np.abs(pos[i] - pos[j]) > 0.2 * np.ptp(pos)
    i, j = i[ok], j[ok]
    if not len(i):
        return None
    k = (depth[i] - depth[j]) / (pos[i] - pos[j])
    i, k = i[np.abs(k) < 0.08], k[np.abs(k) < 0.08]
    if not len(k):
        return None
    hit = np.abs(depth[None] - (depth[i] - k * pos[i])[:, None] - k[:, None] * pos[None]) < tol
    best = hit[hit.sum(axis=1).argmax()]
    for _ in range(2):
        if best.sum() < 12:
            return None
        c = np.polyfit(pos[best], depth[best], 1)
        best = np.abs(depth - np.polyval(c, pos)) < tol
    return best if best.sum() >= 12 else None


class _Edges:
    """The four sides of the photo seen from outside in: row = position along the side, column = depth."""

    def __init__(self, img, box, back=None):
        back = back or Backdrop(img)
        self.thr = back.thr
        self.box, self.size = box, min(box["w"], box["h"])
        self.m = m = max(6, int(0.05 * self.size))  # how far outside the box to look
        grown = {**box, "w": box["w"] + 2 * m, "h": box["h"] + 2 * m}
        self.lab = cv2.cvtColor(extract(img, grown), cv2.COLOR_BGR2LAB).astype(np.int16)
        self.H, self.W = self.lab.shape[:2]
        k = back.scale
        small = {**{n: v * k for n, v in grown.items()}, "angle": box["angle"]}
        full = lambda a, outside: cv2.resize(extract(a, small, outside=outside), (self.W, self.H), interpolation=cv2.INTER_LINEAR)
        self.dev = full(back.dev, 0.0)
        self.wall = full(back.frame, 255) > 127  # the scanner's edge or outside the scan
        self.clipped = set()  # sides that end at the scanner's edge
        self.tol = max(1.5, 0.004 * self.size)

    def view(self, side, of=None):
        a = self.lab if of is None else of
        a = a if side in "LR" else a.swapaxes(0, 1)
        a = a if side in "LT" else a[:, ::-1]
        c = self.m + int(0.04 * (len(a) - 2 * self.m))  # corners are often rounded
        return a[c:len(a) - c], c

    def points(self, side, pos, depth):
        """Back to coordinates around the centre of the box."""
        d = depth if side in "LT" else (self.W if side == "R" else self.H) - 1 - depth
        x, y = (d, pos) if side in "LR" else (pos, d)
        return np.stack([x - (self.W - 1) / 2, y - (self.H - 1) / 2], axis=1)

    def lid(self, side):
        """(first depth where the photo begins, does it meet the scanner's edge?, offset). -1: no background outside."""
        v, c = self.view(side)
        n = self.m * 2 + 1
        v, wall = v[:, :n], self.view(side, self.wall)[0][:, :n]
        on = (self.view(side, self.dev)[0][:, :n] > self.thr).astype(np.uint8)
        on = cv2.erode(on, np.ones((1, 3), np.uint8), anchor=(0, 0), borderValue=0)
        start = np.where(on.any(axis=1), on.argmax(axis=1), -1)
        start[start == 0] = -1
        near = max(3, int(0.006 * self.size))
        against = np.array([s > 0 and wall[i, max(0, s - near):s].any() for i, s in enumerate(start)])
        # Shadow and reflection lie outside the edge: move in to the sharpest step
        grad = np.abs(np.diff(v, axis=1)).sum(axis=2)
        r = max(3, int(0.012 * self.size))
        for i in np.flatnonzero((start > 0) & ~against):
            g = grad[i, start[i] - 1:start[i] + r]
            start[i] += int(g.argmax())
        return start, against, c

    def outer(self, side):
        start, against, c = self.lid(side)
        # Prefer the part of the side with lid in between: only that shows the photo's own edge
        for use, clip in ((~against, False), (np.ones_like(against), True)):
            i = np.flatnonzero((start > 0) & use)
            if len(i) < 0.3 * len(start):
                continue
            hit = _line(i.astype(float), start[i].astype(float), self.tol)
            if hit is not None and hit.sum() >= 0.3 * len(start):
                if clip:
                    self.clipped.add(side)
                return self.points(side, i[hit] + c, start[i][hit])
        return None

    def step(self, side):
        """Sharpest continuous line close to the side of the box, e.g. a photo border."""
        v, c = self.view(side)
        g = np.abs(np.diff(v[:, :self.m * 2 + 1], axis=1)).sum(axis=2)
        photo = self.view(side, self.dev)[0][:, :self.m * 2 + 1] > self.thr
        g[~(photo[:, 1:] & photo[:, :-1])] = 0  # the scanner's own edges are sharp lines too
        i, d = np.arange(len(g)), g.argmax(axis=1)
        strong = g.max(axis=1) > 25
        if strong.sum() < 0.5 * len(g):
            return None
        hit = _line(i[strong].astype(float), d[strong].astype(float), self.tol)
        if hit is None or hit.sum() < 0.5 * len(g):
            return None
        return self.points(side, i[strong][hit] + c, d[strong][hit])

    def rim(self, side):
        """The transition from pale paper border to picture. Returns (points, width) or None."""
        v, c = self.view(side)
        start = self.lid(side)[0]
        # If the lid is not visible, start measuring at the side of the box itself
        typical = int(np.median(start[start > 0])) if (start > 0).mean() > 0.3 else self.m
        start = np.where(start > 0, start, typical)
        near, lim = max(4, int(0.012 * self.size)), int(0.24 * self.size)
        rows = np.arange(len(v))
        idx = np.minimum(start[:, None] + np.arange(near + lim), v.shape[1] - 1)
        p = v[rows[:, None], idx]
        j = p[:, :near, 0].argmax(axis=1)
        top = p[rows, j]
        pale = (top[:, 0] > 150) & (np.abs(top[:, 1:] - 128).max(axis=1) < 26)
        if pale.mean() < 0.25:
            return None
        ref = np.median(top[pale], axis=0)
        good = pale & (np.abs(top - ref).max(axis=1) < 28)
        off = (np.abs(p - ref).max(axis=2) > 20).astype(np.uint8)
        off = cv2.erode(off, np.ones((1, 2), np.uint8), anchor=(0, 0), borderValue=0)
        off[np.arange(off.shape[1])[None] <= j[:, None]] = 0
        good &= off.any(axis=1)
        i = np.flatnonzero(good)
        if len(i) < 0.25 * len(v):
            return None
        stop = off.argmax(axis=1)[i]
        depth = idx[i, stop]
        hit = _line(i.astype(float), depth.astype(float), self.tol)
        if hit is None or hit.sum() < 0.22 * len(v):
            return None
        return self.points(side, i[hit] + c, depth[hit]), float(np.median(stop[hit]))

    def fit(self, sides, inset):
        """Box whose sides follow the lines found. Sides without a line stay put."""
        slopes, weights = [], []
        for side, pts in sides.items():
            if side in self.clipped and set(sides) - self.clipped:
                continue  # the scanner's edge says nothing about how the photo lies
            x, y = pts.T
            k = np.polyfit(x, y, 1)[0] if side in "TB" else -np.polyfit(y, x, 1)[0]
            slopes.append(math.atan(k))
            weights.append(np.ptp(x if side in "TB" else y) * math.sqrt(len(pts)))
        turn = float(np.average(slopes, weights=weights)) if slopes else 0.0
        R = np.array([[math.cos(turn), math.sin(turn)], [-math.sin(turn), math.cos(turn)]])
        w, h = self.box["w"] / 2, self.box["h"] / 2
        lim = dict(L=-w, R=w, T=-h, B=h)
        for side, pts in sides.items():
            q = pts @ R.T
            v, along = (q[:, 0], q[:, 1]) if side in "LR" else (q[:, 1], q[:, 0])
            # Paper is rarely quite square: go to the innermost end of the line, but at most 1.5 % extra
            half = h if side in "LR" else w
            ends = np.polyval(np.polyfit(along, v, 1), [-half, half])
            extra = 0.015 * self.size
            if side in "LT":
                lim[side] = min(ends.max(), np.percentile(v, 92) + extra) + inset
            else:
                lim[side] = max(ends.min(), np.percentile(v, 8) - extra) - inset
        nw, nh = lim["R"] - lim["L"], lim["B"] - lim["T"]
        cx, cy = R.T @ np.array([(lim["L"] + lim["R"]) / 2, (lim["T"] + lim["B"]) / 2])
        a = math.radians(self.box["angle"])
        return dict(cx=float(self.box["cx"] + cx * math.cos(a) - cy * math.sin(a)), cy=float(self.box["cy"] + cx * math.sin(a) + cy * math.cos(a)),
                    w=float(nw), h=float(nh), angle=self.box["angle"] + math.degrees(turn))


def _sane(new, old):
    return new if new["w"] > 0.55 * old["w"] and new["h"] > 0.55 * old["h"] else None


def snap(img, box, back=None):
    """Place the box exactly along the outer edges of the photo."""
    e = _Edges(img, box, back)
    sides = {s: p for s in "LRTB" if (p := e.outer(s)) is not None}
    return _sane(e.fit(sides, 1.0), box) if len(sides) >= 2 else None


def straighten(img, box):
    """Straighten by the edges of the photo. If the border has been cut away, only the angle changes, so it does not come back."""
    back = Backdrop(img)
    whole = snap(img, box, back)
    if whole and box["w"] * box["h"] > 0.95 * whole["w"] * whole["h"]:
        return whole
    e = _Edges(img, box, back)
    sides = {s: p for s in "LRTB" if (p := e.step(s)) is not None}
    if len(sides) >= 2:
        return {**box, "angle": e.fit(sides, 0)["angle"]}
    return {**box, "angle": whole["angle"]} if whole else None


def trim(img, box):
    """Cut away lid and pale paper border, including thin, slanted and partly invisible ones."""
    e = _Edges(img, box)
    rims = {s: r for s in "LRTB" if (r := e.rim(s))}
    thin = 0.012 * e.size
    wide = {s: r[1] for s, r in rims.items() if r[1] > thin}
    # A real border has roughly the same width. Otherwise it is probably a bright sky ending in a straight horizon.
    for s in list(wide):
        others = [v for t, v in wide.items() if t != s]
        most = 5 if len(others) == 3 else 2.2
        if not others or wide[s] > most * float(np.median(others)):
            del rims[s], wide[s]
    sides = {s: r[0] for s, r in rims.items()}
    found = bool(sides)
    outer = {s: p for s in "LRTB" if s not in sides and (p := e.outer(s)) is not None}
    if len(wide) >= 2:  # the picture blends into the border on one side: use the width of the others
        width = float(np.median(list(wide.values())))
        for s, p in list(outer.items()):
            sign = 1 if s in "LT" else -1
            outer[s] = p + (np.array([sign * width, 0]) if s in "LR" else np.array([0, sign * width]))
    new = _sane(e.fit({**sides, **outer}, 1.5), box) if found or outer else None
    if not new or (not found and max(box["w"] - new["w"], box["h"] - new["h"]) < 4):
        return None
    return new


# ---------- orientation ----------
_face_lock = threading.Lock()


@lru_cache(1)
def _faces():
    return cv2.FaceDetectorYN.create(str(Path(__file__).parent / "models/face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.75)


def faces(img):
    """Faces on an upright photo as [x, y, w, h] in fractions of the image."""
    img = np.ascontiguousarray(shrink(img, 1600))
    H, W = img.shape[:2]
    out = []
    for size in (1600, 640):  # large faces are found best in a small image
        im = shrink(img, size)
        h, w = im.shape[:2]
        with _face_lock:
            d = _faces()
            d.setInputSize((w, h))
            _, f = d.detect(im)
        for v in f if f is not None else []:
            x1, y1, x2, y2 = max(0, v[0]), max(0, v[1]), min(w, v[0] + v[2]), min(h, v[1] + v[3])
            if min(x2 - x1, y2 - y1) > 0.012 * max(w, h):
                out.append((float(v[14]), [float(x1 / w), float(y1 / h), float((x2 - x1) / w), float((y2 - y1) / h)]))
        if max(W, H) <= 640:
            break
    keep = []
    for _, r in sorted(out, key=lambda t: -t[0]):
        a = lambda k: max(0, min(r[0] + r[2], k[0] + k[2]) - max(r[0], k[0])) * max(0, min(r[1] + r[3], k[1] + k[3]) - max(r[1], k[1]))
        if all(a(k) < 0.4 * min(r[2] * r[3], k[2] * k[3]) for k in keep):
            keep.append(r)
    return sorted(keep, key=lambda r: r[0])


def guess_quarter(img):
    """Try all four directions and only count faces with the eyes above the mouth."""
    img = shrink(img, 720)
    scores = []
    for q in range(4):
        im = np.ascontiguousarray(np.rot90(img, -q))
        with _face_lock:
            d = _faces()
            d.setInputSize((im.shape[1], im.shape[0]))
            _, f = d.detect(im)
        score = 0.0
        for v in f if f is not None else []:
            # The model also finds sideways faces, but then squeezes eyes and mouth together unnaturally.
            eyes = math.hypot(v[6] - v[4], v[7] - v[5]) / max(1.0, v[2])
            drop = ((v[11] + v[13]) - (v[5] + v[7])) / 2 / max(1.0, v[3])
            score += float(v[14]) ** 2 * min(1.0, max(0.0, eyes) / 0.38) * min(1.0, max(0.0, drop) / 0.3)
        scores.append(score)
    best = int(np.argmax(scores))
    return best if best and scores[best] > 0.35 and scores[best] > 1.2 * scores[0] else 0


# ---------- duplicates ----------
def _phash(gray):
    d = cv2.dct(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32))[:8, :8].flatten()
    return int("".join("1" if v > np.median(d[1:]) else "0" for v in d), 2)


def phashes(img):
    """Hash for all four directions, so a rotated duplicate is found too."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return ",".join(f"{_phash(np.ascontiguousarray(np.rot90(g, -q))):016x}" for q in range(4))


def hash_distance(a, b):
    first = int(a.split(",")[0], 16)
    return min((first ^ int(x, 16)).bit_count() for x in b.split(","))


# ---------- keys and cache ----------
def render_key(p):
    box = {k: round(v, 2) for k, v in p["box"].items()}
    adj = {**ADJ, **p["adj"]}
    if not adj["shadows"]:
        del adj["shadows"]  # added in v5; without this every uploaded photo would look changed
    if not adj.get("dust"):
        adj.pop("dust", None)  # added in v23
    raw = json.dumps([box, p["quarter"] % 4, adj, config.JPEG_QUALITY], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def raw_path(scan_id):
    return config.RAW / f"scan-{scan_id:06d}.tif"


def preview_path(scan_id):
    return config.CACHE / f"scan-{scan_id:06d}.jpg"


@lru_cache(3)
def _preview(path, mtime):
    return read(path)


def load_preview(scan_id):
    p = preview_path(scan_id)
    if not p.exists():
        make_preview(scan_id, read(raw_path(scan_id)))
    return _preview(str(p), p.stat().st_mtime_ns)


def make_preview(scan_id, img):
    tmp = preview_path(scan_id).with_suffix(".tmp.jpg")
    cv2.imwrite(str(tmp), shrink(img, PREVIEW), [cv2.IMWRITE_JPEG_QUALITY, 92])
    tmp.replace(preview_path(scan_id))


def look_key(p):
    """render_key plus the fill colour. It is kept out of render_key so uploaded photos do not look changed."""
    s = db.one("SELECT width, height FROM scans WHERE id=?", p["scan_id"])
    return render_key(p) + (f"-{fill_color()}" if s and s["width"] and has_empty(p["box"], s["width"], s["height"]) else "")


def _render(p, img, scale, W, H, paint):
    out, outline = extract(img, p["box"], p["quarter"], scale), page_outline(p, W, H)
    mask = _photo_mask(out.shape, outline) if outline else None
    out = adjust(out, p["adj"], mask)
    return _paint(out, mask, fill_color()) if outline and paint else out


@lru_cache(3)
def _dustless(path, mtime, dust):
    return film.clean(_preview(path, mtime), cv2.imread(dust, cv2.IMREAD_GRAYSCALE))


def dusty(p):
    return bool(p["adj"].get("dust")) and film.dust_path(p["scan_id"]).exists()


def photo_preview(p):
    """The preview of the whole scan, without dust if that is chosen for the photo."""
    prev = load_preview(p["scan_id"])
    f = preview_path(p["scan_id"])
    return _dustless(str(f), f.stat().st_mtime_ns, str(film.dust_path(p["scan_id"]))) if dusty(p) else prev


def render_preview(p, scan_width, paint=True):
    prev = photo_preview(p)
    f = prev.shape[1] / scan_width
    return _render(p, prev, f, scan_width, prev.shape[0] / f, paint)


def preview_levels(p, W):
    """The levels for Auto, measured the same way as in render_preview."""
    prev = photo_preview(p)
    f = prev.shape[1] / W
    img, outline = extract(prev, p["box"], p["quarter"], f), page_outline(p, W, prev.shape[0] / f)
    return auto_levels(img, _photo_mask(img.shape, outline) if outline else None)


def render_full(p, paint=True):
    raw = read(raw_path(p["scan_id"]), deep=True)
    if dusty(p):
        raw = film.clean(raw, cv2.imread(str(film.dust_path(p["scan_id"])), cv2.IMREAD_GRAYSCALE))
    img = _render(p, raw, 1.0, raw.shape[1], raw.shape[0], paint)
    return cv2.convertScaleAbs(img, alpha=255 / 65535) if img.dtype == np.uint16 else img


# ---------- multiple passes ----------
def _shift(ref, img):
    """Offset between two passes, measured in the tiles with most detail. None if they disagree."""
    n = min(768, *ref.shape)
    tiles = [(y, x) for y in range(0, ref.shape[0] - n + 1, max(1, n // 2)) for x in range(0, ref.shape[1] - n + 1, max(1, n // 2))]
    tiles.sort(key=lambda t: -float(cv2.Laplacian(ref[t[0]:t[0] + n:4, t[1]:t[1] + n:4], cv2.CV_32F).std()))
    win = cv2.createHanningWindow((n, n), cv2.CV_32F)
    found = []
    for y, x in tiles[:6]:
        (dx, dy), sure = cv2.phaseCorrelate(ref[y:y + n, x:x + n].astype(np.float32), img[y:y + n, x:x + n].astype(np.float32), win)
        if sure > 0.15:
            found.append((dx, dy))
    if not found:
        return None
    mid = np.median(found, axis=0)
    spread = np.abs(np.array(found) - mid).max(axis=1)
    return mid if np.abs(mid).max() < 40 and np.median(spread) < 0.5 and (spread < 1).mean() > 0.6 else None


def merge(files, out, dpi):
    """Merge passes of the same scan into one 16-bit image. Returns the number used."""
    first = read(files[0])
    total, used = first.astype(np.uint16), 1
    ref = first[..., 1].copy()
    H, W = ref.shape
    del first
    for f in files[1:]:
        img = read(f)
        if img.shape[:2] != (H, W):
            continue
        d = _shift(ref, img[..., 1])
        if d is None:
            continue
        if np.abs(d).max() > 0.12:
            img = cv2.warpAffine(img, np.float32([[1, 0, d[0]], [0, 1, d[1]]]), (W, H), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        total += img
        used += 1
    if used == 1:
        return 1
    np.multiply(total, 257 / used, out=total, casting="unsafe")
    if not cv2.imwrite(str(out), total, tiff_args(dpi)):
        raise RuntimeError(tr("The merged scan could not be saved."))
    return used


def tiff_args(dpi):
    return [cv2.IMWRITE_TIFF_COMPRESSION, 5, cv2.IMWRITE_TIFF_PREDICTOR, 2, cv2.IMWRITE_TIFF_RESUNIT, 2, cv2.IMWRITE_TIFF_XDPI, dpi, cv2.IMWRITE_TIFF_YDPI, dpi]


from . import film  # noqa: E402  (film uses this module)
