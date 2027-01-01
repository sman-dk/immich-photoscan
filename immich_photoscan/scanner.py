"""Controls SANE through scanimage."""
import logging
import os
import re
import signal
import subprocess
import threading
import time

import cv2
import numpy as np

from . import config
from .i18n import tr

ENV = {**os.environ, "LC_ALL": "C"}
DEMO_ID = "demo:0"
DEVICE = threading.Lock()  # only one process at a time may talk to a scanner
_cache = {"list": None}
_opts = {}
log = logging.getLogger("immich-photoscan")


class ScanError(Exception):
    pass


class Cancelled(Exception):
    pass


def setting_key(device):
    """The scanner's id without the USB port numbers, which change when it is plugged in again."""
    return re.sub(r":\d{3}(?=:|$)", ":*", device)


def devices(refresh=False):
    # The search can take half a minute, because SANE also looks on the network. So only once,
    # until the user presses Search or a scan fails.
    if _cache["list"] and not refresh:
        return _cache["list"]
    if not DEVICE.acquire(timeout=0.2 if _cache["list"] else 60):
        return _cache["list"] or []
    if _cache["list"] and not refresh:  # another search finished in the meantime
        DEVICE.release()
        return _cache["list"]
    start = time.time()
    try:
        out = []
        try:
            r = subprocess.run(["scanimage", "-f", "%d\x1f%v\x1f%m\x1f%t%n"], capture_output=True, text=True, timeout=60, env=ENV)
            for line in r.stdout.splitlines():
                f = line.split("\x1f")
                if len(f) == 4:
                    out.append(dict(id=f[0], name=f"{f[1]} {f[2]}".replace("_", " ").strip(), type=f[3]))
        except FileNotFoundError:
            if not config.DEMO:
                raise ScanError(tr("scanimage is missing. Install the package sane-utils."))
        except subprocess.TimeoutExpired:
            raise ScanError(tr("The search for scanners took too long."))
        if config.DEMO:
            out.append(dict(id=DEMO_ID, name=tr("Demo scanner"), type="simulated"))
        names = [d["name"] for d in out]
        for d in out:
            if names.count(d["name"]) > 1:
                d["name"] += f" ({d['id']})"
        for d in out:
            d["key"] = setting_key(d["id"])
        _cache.update(list=out)
        log.info("Found %d scanner(s) in %.1f s", len(out), time.time() - start)
        if refresh:
            _opts.clear()
        return out
    finally:
        DEVICE.release()


def parse_options(text):
    o = {}
    for line in text.splitlines():
        m = re.match(r"^\s{2,}(-{1,2}[\w-]+)(?:\[=\([^)]*\)\])?\s+(.+?)\s+\[([^\[\]]*)\]\s*(?:\[[^\]]*\])?\s*$", line)
        if m and m[3] != "inactive":
            o[m[1].lstrip("-")] = (m[2], m[3])
    return o


def _range_max(spec):
    m = re.search(r"\.\.(-?[\d.]+)", spec)
    return float(m[1]) if m else None


def describe(o):
    dpis = []
    if "resolution" in o:
        spec = o["resolution"][0]
        rng = re.match(r"(\d+)(?:\.\d+)?\.\.(\d+)", spec)
        if rng:
            dpis = [d for d in (150, 200, 300, 400, 600, 800, 1200, 1600, 2400, 3200, 4800, 6400, 9600) if int(rng[1]) <= d <= int(rng[2])]
        else:
            dpis = [int(float(x)) for x in re.findall(r"\d+(?:\.\d+)?", spec.split("(")[0])]
    choices = lambda k: re.sub(r"\s*\(.*\)$", "", o[k][0]).split("|") if k in o else []
    modes = choices("mode")
    mode = next((m for m in modes if re.fullmatch(r"colou?r", m, re.I)), next((m for m in modes if re.search("colou?r", m, re.I)), None))
    every = choices("source")
    sources = [s for s in every if not INFRARED.search(s)]
    ir = next((("mode", m) for m in modes if INFRARED.search(m)), next((("source", s) for s in every if INFRARED.search(s)), None))
    default = next((s for s in sources if "flatbed" in s.lower()), o["source"][1] if "source" in o else None)
    tune = {}
    for k in ("brightness", "contrast"):  # the scanner's own processing, before the image is reduced to 8 bits
        if k in o and (m := re.match(r"(-?\d+)\.\.(-?\d+)", o[k][0])):
            tune[k] = dict(min=int(m[1]), max=int(m[2]), default=int(float(o[k][1])))
    return dict(tune=tune, dpis=dpis, dpi=600 if 600 in dpis else (max([d for d in dpis if d <= 600], default=max(dpis)) if dpis else None),
                sources=sources, source=default, mode=mode, films=[s for s in sources if is_film(s)], ir=ir,
                **{f"depth{n}": "depth" in o and str(n) in re.findall(r"\d+", o["depth"][0]) for n in (8, 16)},
                x=_range_max(o["x"][0]) if "x" in o else None, y=_range_max(o["y"][0]) if "y" in o else None)


def options(device, source=None, mode=None):
    """What the scanner can do. Resolutions depend on the source, and on some scanners on the mode as well."""
    if device not in [d["id"] for d in devices()]:
        raise ScanError(tr("The scanner can no longer be found. Refresh the list."))
    if device == DEMO_ID:
        return dict(tune={}, dpis=[150, 300, 600], dpi=300, sources=["Flatbed"], source="Flatbed", mode="Color", films=[], ir=None, depth8=True, depth16=False, x=210, y=297)
    if (device, source, mode) in _opts:
        return _opts[device, source, mode]
    if not DEVICE.acquire(timeout=0.2):
        raise ScanError(tr("The scanner is in use right now."))
    try:
        r = subprocess.run(["scanimage", "-d", device, *(["--source", source] if source else []), *(["--mode", mode] if mode else []), "-A"],
                           capture_output=True, text=True, timeout=60, env=ENV)
    except subprocess.TimeoutExpired:
        raise ScanError(tr("The scanner is not responding."))
    finally:
        DEVICE.release()
    o = describe(parse_options(r.stdout))
    if r.returncode or not (o["dpis"] or o["mode"]):
        raise ScanError(friendly(r.stderr))
    _opts[device, source, mode] = o
    if source is None and mode is None:
        _opts[device, o["source"], None] = o  # the default source then needs no second lookup
    return o


def friendly(err):
    low = err.lower()
    for k, v in {"busy": tr("The scanner is being used by another program."), "access": tr("No access to the scanner. Is the user in the scanner group?"),
                 "invalid argument": tr("The scanner rejected the settings or is unplugged."), "i/o": tr("The connection to the scanner was lost."),
                 "cover": tr("The scanner’s lid is open."), "jam": tr("The paper is jammed."), "out of documents": tr("The feeder is empty.")}.items():
        if k in low:
            return v
    lines = [x for x in err.replace("\r", "\n").splitlines() if x.strip() and "Progress" not in x]
    return (lines[-1] if lines else tr("The scanner reported an unknown error."))[:300]


INFRARED = re.compile("infra", re.I)


def is_film(source):
    """A source that shines light through the original."""
    return bool(source and re.search(r"transpar|\btpu|\btma|film|slide|negative|positive", source, re.I))


def is_feeder(source):
    return bool(source and re.search(r"feeder|adf|duplex", source, re.I))


def scan(device, dpi, source, outdir, on_progress, cancel, passes=1, tune=None):
    """Scan to TIFF files in outdir. Returns the paths: one per page or one per pass."""
    if is_feeder(source):
        passes = 1
    files, seed = [], int(time.time())
    for n in range(passes):
        d = outdir / f"g{n}"
        d.mkdir()
        part = lambda v, n=n: on_progress((n * 100 + v) / passes)
        files += [_demo(dpi, d / "p0001.tif", part, cancel, seed, n)] if device == DEMO_ID else _scan(device, dpi, source, d, part, cancel, tune or {})
    return files


def grab(device, dpi, source, outdir, on_progress, cancel, tune=None, area=None, ir=None):
    """One area (left, top, width, height in mm), in colour or with the infrared light from options()["ir"]."""
    mode = None
    if ir:
        source, mode = (ir[1], None) if ir[0] == "source" else (source, ir[1])
        have = options(device, source, mode)["dpis"]
        dpi = max([d for d in have if d <= dpi], default=min(have))
    return _scan(device, dpi, source, outdir, on_progress, cancel, tune or {}, area, mode)[0], dpi


def _scan(device, dpi, source, outdir, on_progress, cancel, tune, area=None, mode=None):
    o = options(device, source if source else None, mode)
    if dpi not in o["dpis"]:
        raise ScanError(tr("The scanner does not support that resolution."))
    if source and source not in o["sources"] and not INFRARED.search(source):
        raise ScanError(tr("Unknown scanner source."))
    # The order matters: a new source can reset the mode, and both can reset the resolution
    cmd = ["scanimage", "-d", device, "--format=tiff", "--progress"]
    if source:
        cmd += ["--source", source]
    if mode or o["mode"]:
        cmd += ["--mode", mode or o["mode"]]
    if o["depth16"] and (is_film(source) or INFRARED.search(source or "")):
        cmd += ["--depth", "16"]
    elif o["depth8"]:
        cmd += ["--depth", "8"]
    cmd += ["--resolution", str(dpi)]
    for k, t in o["tune"].items():
        if k in tune and tune[k] != t["default"]:
            cmd += [f"--{k}={min(t['max'], max(t['min'], int(tune[k])))}"]
    if area:
        cmd += [x for k, v in zip(("-l", "-t", "-x", "-y"), area) for x in (k, f"{v:.3f}")]
    elif o["x"] and o["y"]:
        cmd += ["-x", f"{o['x']:g}", "-y", f"{o['y']:g}"]
    feeder = is_feeder(source)
    single = outdir / "p0001.tif"
    if feeder:
        cmd.append(f"--batch={outdir}/p%04d.tif")
    with DEVICE:
        with open(os.devnull if feeder else single, "wb") as f:
            p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.PIPE, env=ENV)
            done = threading.Event()

            def watch():
                sent = 0.0
                while not done.wait(0.2):
                    if cancel.is_set() and not sent:
                        p.send_signal(signal.SIGINT)
                        sent = time.time()
                    elif sent and time.time() - sent > 20:
                        p.kill()

            threading.Thread(target=watch, daemon=True).start()
            err, buf, begun, moving = "", b"", time.time(), None
            while chunk := p.stderr.read1(4096):
                buf = (buf + chunk)[-8192:]
                err = buf.decode(errors="replace")
                if m := re.findall(r"Progress: ([\d.]+)%", err):
                    if moving is None and float(m[-1]) > 0:
                        moving = time.time()
                    on_progress(float(m[-1]))
            rc = p.wait()
            log.info("Scan: %.1f s to first data, %.1f s in total", (moving or time.time()) - begun, time.time() - begun)
            done.set()
    if cancel.is_set():
        raise Cancelled()
    files = sorted(x for x in outdir.glob("p*.tif") if x.stat().st_size)
    # 7 = the feeder is empty, which is the normal end of a stack
    if rc and not (feeder and files and rc == 7):
        _cache["list"] = None  # perhaps unplugged or under a new name
        _opts.clear()
        if is_film(source) and "cancel" in err.lower():
            raise ScanError(tr("The scanner stopped by itself. Has the white sheet been taken out of the lid?"))
        raise ScanError(friendly(err))
    if not files:
        raise ScanError(tr("The scanner did not deliver an image."))
    return files


def _demo(dpi, path, on_progress, cancel, seed, n):
    rng = np.random.default_rng(seed)
    H, W = int(297 / 25.4 * dpi), int(210 / 25.4 * dpi)
    page = np.full((H, W, 3), 236, np.uint8)
    for cx, cy in ((0.27, 0.2), (0.74, 0.22), (0.5, 0.68)):
        big = cy > 0.5
        pw, ph = (int(150 / 25.4 * dpi), int(100 / 25.4 * dpi)) if big else (int(84 / 25.4 * dpi), int(105 / 25.4 * dpi))
        yy, xx = np.mgrid[0:ph, 0:pw].astype(np.float32)
        yy, xx = yy / ph, xx / pw
        sky, land = rng.uniform((150, 120, 80), (230, 190, 170)), rng.uniform((30, 70, 50), (80, 130, 120))
        hor = 0.55 + 0.08 * np.sin(xx * rng.uniform(4, 9) + rng.uniform(0, 6)) + 0.03 * np.sin(xx * 23)
        im = np.where((yy < hor)[..., None], sky * (0.75 + 0.35 * yy[..., None]), land * (1.25 - 0.6 * yy[..., None]))
        sx, sy = rng.uniform(0.2, 0.8), rng.uniform(0.12, 0.3)
        im[((xx - sx) * pw) ** 2 + ((yy - sy) * ph) ** 2 < (0.06 * pw) ** 2] = (170, 225, 245)
        im = np.clip(im * 0.8 + 25 + rng.normal(0, 2, im.shape), 0, 255).astype(np.uint8)
        b = int(3 / 25.4 * dpi)
        im[:b], im[-b:], im[:, :b], im[:, -b:] = 250, 250, 250, 250
        M = cv2.getRotationMatrix2D((pw / 2, ph / 2), rng.uniform(-6, 6), 1)
        M[:, 2] += (cx * W - pw / 2, cy * H - ph / 2)
        warped = cv2.warpAffine(im, M, (W, H), flags=cv2.INTER_LINEAR)
        mask = cv2.warpAffine(np.full((ph, pw), 255, np.uint8), M, (W, H))
        shadow = cv2.GaussianBlur(cv2.dilate(mask, np.ones((5, 5), np.uint8)), (0, 0), dpi / 100)
        page = (page * (1 - 0.25 * shadow[..., None] / 255)).astype(np.uint8)
        page[mask > 127] = warped[mask > 127]
    for i in range(20):
        if cancel.wait(0.1):
            raise Cancelled()
        on_progress((i + 1) * 5)
    noise = np.random.default_rng(seed + n + 1).normal(0, 3, page.shape)
    page = np.roll(np.clip(page + noise, 0, 255).astype(np.uint8), (n, -n), (0, 1))
    cv2.imwrite(str(path), page)
    return path
