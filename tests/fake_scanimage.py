#!/usr/bin/env python3
"""Behaves like scanimage with a CanoScan 9000F, as described by SANE's pixma driver (pixma_mp800.c):
a new source resets mode and resolution, film is always 16 bits with linear light values, and infrared stops at 2400 DPI."""
import json
import os
import sys

import cv2
import numpy as np

DEV, TPU = "pixma:04A91908_TEST", "Transparency Unit"
W, H = 216.07, 297.01
log = os.environ.get("FAKE_LOG")
SLIDES = [(40, 60, 0.0, "coffee"), (105, 60, 1.2, "astronaut"), (40, 130, 0.0, "chelsea")]  # centre in mm, angle, picture
DUST = [(-10, -4, 0.12), (3, 5, 0.2), (12, -7, 0.1), (-4, 8, 0.15)]
HAIR = [(-14, 3), (-9, 5), (-5, 2), (0, 3.5)]


def dpis(source, mode):
    return [600, 1200, 2400] if source == TPU and mode == "Infrared" else [300 * 2 ** i for i in range(6)] if source == TPU else [75 * 2 ** i for i in range(7)]


def picture(name):
    from skimage import data
    im = cv2.cvtColor(getattr(data, name)(), cv2.COLOR_RGB2BGR)
    h = im.shape[1] * 2 // 3
    y = (im.shape[0] - h) // 2
    return im[y:y + h] if y >= 0 else im


def film(l, t, w, h, dpi, ir):
    f = dpi / 25.4
    if t > 0:
        t += float(os.environ.get("FAKE_OFF", 0.5))  # parts of the glass are a little off compared with the whole
    if ir:
        l, t = l - 0.06, t + 0.03  # the infrared pass is shifted a little
    size = (round(w * f), round(h * f))
    out = np.full((size[1], size[0], 3), 0.0006, np.float32)
    at = lambda x, y: (round((x - l) * f * 256), round((y - t) * f * 256))
    cv2.rectangle(out, at(40, 4), at(170, 16), (0.95,) * 3, -1, shift=8)     # the calibration window
    cv2.rectangle(out, at(88, 118), at(122, 141), (0.95,) * 3, -1, shift=8)  # a place without a slide
    for cx, cy, a, name in SLIDES:
        im = picture(name)
        k, c, s = 35 / im.shape[1], np.cos(np.radians(a)), np.sin(np.radians(a))
        x0, y0 = -im.shape[1] / 2 * k, -im.shape[0] / 2 * k
        M = np.float32([[k * c * f, -k * s * f, (cx - l + x0 * c - y0 * s) * f], [k * s * f, k * c * f, (cy - t + x0 * s + y0 * c) * f]])
        lin = np.maximum((im.astype(np.float32) / 255) ** 2.2, 0.002)
        if ir:
            lin = (0.8 * lin ** (0.9 if os.environ.get("FAKE_KODACHROME") else 0.04))
            lin = np.repeat(lin[..., 2:3], 3, axis=2)
        m = cv2.warpAffine(np.ones(im.shape[:2], np.float32), M, size)
        out = np.where(m[..., None] > 0.5, cv2.warpAffine(lin, M, size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE), out)
        for x, y, r in DUST:
            cv2.circle(out, at(cx + x, cy + y), max(1, round(r * f * 256)), (0.01,) * 3, -1, shift=8)
        pts = np.array([at(cx + x, cy + y) for x, y in HAIR], np.int32)
        cv2.polylines(out, [pts], False, (0.01,) * 3, max(1, round(0.08 * f)), shift=8)
    out = out * 65535 + np.random.default_rng(1).normal(0, 40, out.shape)
    out = np.clip(out, 0, 65535).astype(np.uint16)
    return out[..., 2] if ir else out


def glass(l, t, w, h, dpi):
    f, im = dpi / 25.4, picture("coffee")
    size = (round(w * f), round(h * f))
    k = 90 / im.shape[1]
    M = np.float32([[k * f, 0, (30 - l) * f], [0, k * f, (40 - t) * f]])
    m = cv2.warpAffine(np.full(im.shape[:2], 255, np.uint8), M, size)
    out = np.full((size[1], size[0], 3), 238, np.uint8)
    out[m > 127] = cv2.warpAffine(im, M, size)[m > 127]
    return out


def main(a):
    if log:
        with open(log, "a") as g:
            g.write(json.dumps(a) + "\n")
    if "-f" in a:
        return print("\x1f".join((DEV, "CANON", "CanoScan 9000F", "multi-function peripheral")))
    st, show, i = dict(source="Flatbed", mode="Color", resolution=75, l=0, t=0, x=W, y=H), False, 0
    while i < len(a):
        k = a[i].lstrip("-")
        if k == "A":
            show = True
        elif k in ("d", "source", "mode", "resolution", "l", "t", "x", "y"):
            i += 1
            v = a[i]
            if k == "source":
                st.update(source=v, mode="Color")
                st["resolution"] = min(dpis(v, "Color"))
            elif k == "mode":
                st["mode"] = v
                st["resolution"] = max(st["resolution"], min(dpis(st["source"], v)))
            elif k == "resolution":
                if int(v) not in dpis(st["source"], st["mode"]):
                    sys.exit("scanimage: setting of option --resolution failed (Invalid argument)")
                st[k] = int(v)
            elif k in "ltxy":
                st[k] = float(v)
        elif not a[i].startswith(("--format", "--progress")):
            sys.exit(f"scanimage: unrecognized option '{a[i]}'")
        i += 1
    if show:
        modes = ["Color", "Gray"] + (["Infrared"] if st["source"] == TPU else ["48 bits color", "16 bits gray"])
        return print(f"""
Options specific to device `{DEV}':
  Scan mode:
    --resolution auto||{'|'.join(map(str, dpis(st['source'], st['mode'])))}dpi [{st['resolution']}]
        Sets the resolution of the scanned image.
    --mode auto|{'|'.join(modes)} [{st['mode']}]
    --source Flatbed|{TPU} [{st['source']}]
    --button-controlled[=(yes|no)] [no]
  Geometry:
    -l auto|0..{W}mm [0]
    -t auto|0..{H}mm [0]
    -x auto|0..{W}mm [{W}]
    -y auto|0..{H}mm [{H}]""")
    w, h = min(st["x"], W - st["l"]), min(st["y"], (250.6 if st["source"] == TPU else H) - st["t"])
    if st["source"] == TPU:
        im = film(st["l"], st["t"], w, h, st["resolution"], st["mode"] == "Infrared")
    else:
        im = glass(st["l"], st["t"], w, h, st["resolution"])
    sys.stderr.write("Progress: 50.0%\rProgress: 100.0%\r")
    sys.stdout.buffer.write(cv2.imencode(".tif", im)[1].tobytes())


main(sys.argv[1:])
