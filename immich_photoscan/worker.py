"""Background work. Three independent threads: scanning, processing and upload/export."""
import logging
import queue
import shutil
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2

from . import config, db, film, imaging, immich, meta, people, scanner
from .i18n import tr

log = logging.getLogger("immich-photoscan")
job = {"active": False, "scan_id": None, "progress": 0, "parent": None, "step": 0, "steps": 0}
WHOLE = 1200  # above this resolution only the frames are scanned, never the whole glass
_cancel = threading.Event()
_process, _upload = queue.Queue(), queue.Queue()
META_COLS = ("date_prec", "y", "m", "d", "circa", "date_base", "description", "place_id", "faces", "tags", "album", "skipped")


def start_scan(device, dpi, source, stack_id, passes=1, bright=True):
    """Scan everything, or make a quick preview if the frames are to be scanned one by one in high resolution."""
    area, o, lit = None, scanner.options(device, source), scanner.is_film(source)
    if lit or (dpi > WHOLE and not scanner.is_feeder(source)):
        if dpi not in o["dpis"] and not lit:
            raise scanner.ScanError(tr("The scanner does not support that resolution."))
        key = scanner.setting_key(device)
        area = dict(film=lit, ir=bool(o["ir"]) and lit, bright=bright and lit, dpis=[d for d in o["dpis"] if d >= 600] or o["dpis"], dpi=dpi, flip=bool(db.setting("flip", {}).get(key)))
        dpi, passes = min([d for d in o["dpis"] if d >= 300], default=max(o["dpis"])), 1
    name = next((d["name"] for d in scanner.devices() if d["id"] == device), device)
    with db.LOCK:
        if job["active"]:
            raise scanner.ScanError(tr("A scan is already in progress."))
        sid = db.insert("scans", created=db.now(), device=device, scanner=name, dpi=dpi, source=source, stack_id=stack_id, status="scanning", area=area)
        job.update(active=True, scan_id=sid, progress=0, parent=None, step=0, steps=0)
        _cancel.clear()
    threading.Thread(target=_scan, args=(sid, device, dpi, source, stack_id, name, passes, area), daemon=True).start()
    return sid


def cancel_scan():
    _cancel.set()


def _scan(sid, device, dpi, source, stack_id, name, passes, area=None):
    tmp = Path(tempfile.mkdtemp(dir=config.TMP))
    try:
        files = scanner.scan(device, dpi, source, tmp, lambda v: job.update(progress=round(v)), _cancel, passes, db.setting("scanner", {}).get(scanner.setting_key(device)))
        if len(files) > 1 and not scanner.is_feeder(source):
            used = imaging.merge(files, tmp / "merged.tif", dpi)
            log.info("Used %d of %d passes", used, len(files))
            if used < len(files):
                db.update("scans", sid, error=tr("Only {n} of {total} passes matched. Did the photo move?", n=used, total=len(files)))
            files = [tmp / "merged.tif" if used > 1 else files[0]]
        for i, f in enumerate(files):
            n = sid if i == 0 else db.insert("scans", created=db.now(), device=device, scanner=name, dpi=dpi, source=source,
                                             stack_id=stack_id, status="processing")
            if area and area["bright"]:
                _brighten(f, dpi)
            f.replace(imaging.raw_path(n))
            db.update("scans", n, status="processing", flip=int(bool(db.setting("flip", {}).get(scanner.setting_key(device)))))
            _process.put(n)
    except scanner.Cancelled:
        db.update("scans", sid, status="cancelled")
    except scanner.ScanError as e:
        db.update("scans", sid, status="failed", error=str(e))
    except Exception:
        log.exception("Scanning failed")
        db.update("scans", sid, status="failed", error=tr("Unexpected error while scanning. See the log."))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        job.update(active=False)
        db.bump()


def _brighten(f, dpi):
    img = imaging.read(f, deep=True)
    if img.dtype == "uint16" and not cv2.imwrite(str(f), film.brighten(img), imaging.tiff_args(dpi)):
        raise RuntimeError(tr("The scan could not be saved."))


# ---------- one scan per frame ----------
def frame_size(box, s, keep):
    """(width, height) in pixels when the frame is scanned and saved with keep dpi."""
    r = film.region(box, s["width"], s["height"], s["dpi"])
    return [(b - a) * keep / s["dpi"] for a, b in ((r[0], r[2]), (r[1], r[3]))]


def start_frames(sid, dpi, keep, dust):
    """Scan each frame on a preview in high resolution. The photos move to the new scans one by one."""
    with db.LOCK:
        s = db.one("SELECT * FROM scans WHERE id=?", sid)
        ps = db.rows("SELECT * FROM photos WHERE scan_id=? AND deleted=0 ORDER BY id", sid)
        if job["active"]:
            raise scanner.ScanError(tr("A scan is already in progress."))
        if not s["area"] or s["ready"]:
            raise ValueError(tr("This scan is not a preview."))
        if not ps:
            raise ValueError(tr("There are no photos on the scan. Add a frame, or delete the scan."))
        if dpi not in s["area"]["dpis"] or keep not in (dpi, dpi // 2):
            raise ValueError(tr("The scanner does not support that resolution."))
        sizes = [w * h for w, h in (frame_size(p["box"], s, dpi) for p in ps)]
        if max(sizes) > film.MAX_PIXELS:
            raise ValueError(tr("Frame {n} is too large for {dpi} DPI. Choose a lower resolution, or make the frame smaller.", n=sizes.index(max(sizes)) + 1, dpi=dpi))
        depth = 6 if s["area"]["film"] else 3
        if shutil.disk_usage(config.RAW).free < depth * (sum(sizes) * (keep / dpi) ** 2 + 2 * max(sizes)) + 1e9:
            raise ValueError(tr("There is not enough free disk space."))
        job.update(active=True, scan_id=sid, progress=0, parent=sid, step=1, steps=len(ps))
        db.update("scans", sid, error=None)
        _cancel.clear()
    threading.Thread(target=_frames, args=(s, ps, dpi, keep, dust and s["area"]["ir"]), daemon=True).start()


def _frames(s, ps, dpi, keep, dust):
    try:
        for n, p in enumerate(ps):
            job.update(step=n + 1, progress=0)
            tmp = Path(tempfile.mkdtemp(dir=config.TMP))
            try:
                _frame(s, p, dpi, keep, dust, tmp)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        if not db.one("SELECT id FROM photos WHERE scan_id=? AND deleted=0", s["id"]):
            remove_scan(s["id"])  # every frame now has its own scan
    except scanner.Cancelled:
        pass
    except (scanner.ScanError, ValueError) as e:
        db.update("scans", s["id"], error=str(e))
    except Exception:
        log.exception("Scanning the frames failed")
        db.update("scans", s["id"], error=tr("Unexpected error while scanning. See the log."))
    finally:
        job.update(active=False)
        db.bump()


def _frame(s, p, dpi, keep, dust, tmp):
    a, W, H, sid = s["area"], s["width"], s["height"], None
    r = film.region(p["box"], W, H, s["dpi"])
    spot = film.on_glass(r, W, H, s["dpi"], a["flip"])
    tune = db.setting("scanner", {}).get(scanner.setting_key(s["device"]))
    (tmp / "c").mkdir()
    (tmp / "i").mkdir()
    half = 0.5 if dust else 1
    f, _ = scanner.grab(s["device"], dpi, s["source"], tmp / "c", lambda v: job.update(progress=round(v * half)), _cancel, tune, spot)
    light = None
    if dust:
        g, ir_dpi = scanner.grab(s["device"], dpi, s["source"], tmp / "i", lambda v: job.update(progress=round(50 + v / 2)), _cancel, None, spot, scanner.options(s["device"], s["source"])["ir"])
        light = cv2.imread(str(g), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_ANYDEPTH)
        light = light if light.dtype == "uint16" else light.astype("uint16") * 257
    job.update(progress=100)
    img = imaging.read(f, deep=True)
    f.unlink()
    turn = lambda x: x[::-1, ::-1].copy() if a["flip"] else x
    img = turn(img)
    if a["bright"] and img.dtype == "uint16":
        img = film.brighten(img)
    if keep < dpi:  # the scanner's high resolution has little real detail, so half of it holds the same picture
        img = cv2.resize(img, (img.shape[1] // 2, img.shape[0] // 2), interpolation=cv2.INTER_AREA)
    mask = film.dust_mask(turn(light), img, ir_dpi) if dust else None
    box = imaging.fit_page(film.place(imaging.read(imaging.raw_path(s["id"]), deep=True), p["box"], r, img), img.shape[1], img.shape[0])
    if not box:
        raise ValueError(tr("The frame is outside the scan."))
    if _cancel.is_set():
        raise scanner.Cancelled()
    note = tr("The dust could not be removed. The film blocks infrared light, as Kodachrome and black-and-white film do.") if dust and mask is None else None
    try:
        sid = db.insert("scans", created=db.now(), device=s["device"], scanner=s["scanner"], dpi=keep, source=s["source"], stack_id=s["stack_id"], status="scanning",
                        width=img.shape[1], height=img.shape[0], dust=int(mask is not None), error=note)
        if not cv2.imwrite(str(imaging.raw_path(sid)), img, imaging.tiff_args(keep)):
            raise RuntimeError(tr("The scan could not be saved."))
        if mask is not None and not cv2.imwrite(str(film.dust_path(sid)), mask, [cv2.IMWRITE_PNG_COMPRESSION, 6]):
            raise RuntimeError(tr("The scan could not be saved."))
        imaging.make_preview(sid, cv2.convertScaleAbs(imaging.shrink(img, imaging.PREVIEW), alpha=255 / 65535) if img.dtype == "uint16" else img)
    except Exception:
        if sid:
            remove_scan(sid)
        raise
    del img
    with db.LOCK:  # the photo keeps its number, and with it everything already written about it
        now = db.one("SELECT adj FROM photos WHERE id=?", p["id"])["adj"]
        db.update("photos", p["id"], scan_id=sid, box=box, adj={**now, "dust": 1} if mask is not None else now, faces_key=None, updated=db.now())
        db.update("scans", sid, status="done", ready=1)
    refresh_hash(p["id"])


def remove_scan(i):
    """Deletes a scan, its files and its photos here. Immich is never touched."""
    for p in db.rows("SELECT * FROM photos WHERE scan_id=?", i):
        if p["export_path"]:
            meta.remove_export(p["export_path"])
        for f in (*config.CACHE.glob(f"foto-{p['id']:06d}-*"), *config.CACHE.glob(f"base-{p['id']:06d}-*")):
            f.unlink(missing_ok=True)
    db.execute("DELETE FROM photos WHERE scan_id=?", i)
    db.execute("DELETE FROM scans WHERE id=?", i)
    for f in (imaging.raw_path(i), imaging.preview_path(i), film.dust_path(i)):
        f.unlink(missing_ok=True)


def add_photo(scan, box, like=None, quarter=None, img=None):
    """Create a photo with the batch's defaults or a copy of another photo's data."""
    if like:
        v = {k: like[k] for k in META_COLS} | {"adj": like["adj"], "quarter": like["quarter"]}
    else:
        st = db.one("SELECT * FROM stacks WHERE id=?", scan["stack_id"]) if scan["stack_id"] else None
        df = st["defaults"] if st else {}
        v = meta.check_date(df.get("date")) | {k: df[k] for k in ("place_id", "tags", "album", "adj") if k in df}
        v["faces"] = [dict(id=f"s{n}", person=i, box=None) for n, i in enumerate(df.get("people", []))]
        if v.get("place_id") and not db.one("SELECT id FROM places WHERE id=?", v["place_id"]):
            v["place_id"] = None
        if quarter is None and img is not None:
            quarter = imaging.guess_quarter(imaging.extract(img, box, 0, img.shape[1] / scan["width"]))
        v.setdefault("adj", db.setting("adj", {}))
        v["quarter"] = quarter or 0
    with db.LOCK:
        if v["date_base"]:
            v["seq"] = next_seq(v["date_base"])
        t = db.now()
        pid = db.insert("photos", scan_id=scan["id"], stack_id=scan["stack_id"], created=t, updated=t, box=box, **v)
    refresh_hash(pid)
    return pid


def next_seq(base):
    return db.one("SELECT COALESCE(MAX(seq)+1,0) n FROM photos WHERE date_base=?", base)["n"]


def refresh_hash(pid):
    p = db.one("SELECT p.*, s.width sw FROM photos p JOIN scans s ON s.id=p.scan_id WHERE p.id=?", pid)
    key = imaging.render_key(p)
    if p["phash_key"] != key:
        db.update("photos", pid, phash=imaging.phashes(imaging.shrink(imaging.render_preview(p, p["sw"]), 400)), phash_key=key)


def detect(sid):
    scan = db.one("SELECT * FROM scans WHERE id=?", sid)
    prev = imaging.load_preview(sid)
    f = scan["width"] / prev.shape[1]
    lit = scan["area"] and scan["area"]["film"]
    found = film.detect(prev, scan["dpi"] / f / 25.4) if lit else imaging.detect(prev)
    db.update("scans", sid, error=None if found else tr("No slides were found. Press “Add frame”, and place the frame yourself."))
    for b in found:
        if box := imaging.fit_page({k: v if k == "angle" else v * f for k, v in b.items()}, scan["width"], scan["height"]):
            add_photo(scan, box, img=prev)


def _process_loop():
    while True:
        sid = _process.get()
        try:
            raw = imaging.raw_path(sid)
            if db.one("SELECT flip FROM scans WHERE id=?", sid)["flip"]:
                _turn(raw, db.one("SELECT dpi FROM scans WHERE id=?", sid)["dpi"])
                db.update("scans", sid, flip=0)
            img = imaging.read(raw, deep=True)
            if img.dtype != "uint8":  # merged from several passes and already compressed
                img = imaging.read(raw)
                packed = True
            else:
                packed = False
            imaging.make_preview(sid, img)
            db.update("scans", sid, width=img.shape[1], height=img.shape[0])
            if not packed:
                _compress(raw, img, db.one("SELECT dpi FROM scans WHERE id=?", sid)["dpi"])
            del img
            if not db.one("SELECT id FROM photos WHERE scan_id=?", sid):
                detect(sid)
            db.update("scans", sid, status="done")
        except Exception as e:
            log.exception("Processing failed")
            db.update("scans", sid, status="failed", error=tr("The scan could not be processed: {error}", error=e))


def _turn(raw, dpi):
    """Turn the scan 180 degrees without loss. The original is only replaced once the copy has been verified."""
    img, tmp = imaging.read(raw, deep=True)[::-1, ::-1].copy(), raw.with_suffix(".turned.tif")
    if not cv2.imwrite(str(tmp), img, imaging.tiff_args(dpi)) or not (imaging.read(tmp, deep=True) == img).all():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(tr("the scan could not be turned"))
    tmp.replace(raw)


def _compress(raw, img, dpi):
    """Lossless compression; the original is only replaced once the copy has been verified."""
    tmp = raw.with_suffix(".tmp.tif")
    ok = cv2.imwrite(str(tmp), img, imaging.tiff_args(dpi))
    if ok and tmp.stat().st_size < raw.stat().st_size and (imaging.read(tmp) == img).all():
        tmp.replace(raw)
    else:
        tmp.unlink(missing_ok=True)


def queue_upload(ids, tags=()):
    day = f"{datetime.now():%Y-%m-%d}"
    n = 0
    for i in dict.fromkeys(ids):
        with db.LOCK:
            p = db.one("SELECT p.*, (SELECT name FROM stacks WHERE id=p.stack_id) stack FROM photos p JOIN scans s ON s.id=p.scan_id WHERE p.id=? AND deleted=0 AND s.ready=1", i)
            if not p or p["upload_state"]:
                continue
            new = meta.upload_tags(p["tags"], tags, p["stack"], day)
            if new != p["tags"]:
                db.update("photos", i, tags=new, updated=db.now())
            db.update("photos", i, upload_state="queued", upload_error=None)
        _upload.put(i)
        n += 1
    return n


def _upload_loop():
    while True:
        i = _upload.get()
        if isinstance(i, tuple):
            try:
                immich.recheck(i[1])
            except Exception:
                log.exception("Checking faces failed")
            _waiting.discard(i[1])
            continue
        try:
            db.update("photos", i, upload_state="uploading")
            immich.sync(i)
            err = None
        except (immich.ImmichError, RuntimeError, ValueError) as e:
            err = str(e)
        except Exception as e:
            log.exception("Upload failed")
            err = tr("Unexpected error: {error}. See the log.", error=type(e).__name__)
        db.update("photos", i, upload_state=None, upload_error=err)


_waiting = set()


def find_faces(scan_id=None):
    """Suggest faces on prepared photos where the crop is new."""
    for p in db.rows("SELECT p.id, box, quarter, faces_key FROM photos p JOIN scans s ON s.id=p.scan_id WHERE s.ready=1 AND deleted=0 AND (? IS NULL OR s.id=?) ORDER BY p.id DESC", scan_id, scan_id):
        if p["faces_key"] == people.cut_key(p):
            continue
        try:
            people.find(p["id"])
        except Exception:
            log.exception("Could not look for faces on photo %s", p["id"])


def _archive_loop():
    """Keep the finished local files up to date for approved photos, and back up the database daily."""
    failed = {}
    while True:
        try:
            db.backup()
            limit = (datetime.now(timezone.utc) - timedelta(seconds=8)).isoformat()
            find_faces()
            for p in db.rows("SELECT id, immich_state FROM photos WHERE deleted=0 AND upload_state IS NULL AND immich_state LIKE '%\"recheck\"%'"):
                if p["immich_state"]["recheck"][0] < time.time() and p["id"] not in _waiting:
                    _waiting.add(p["id"])
                    _upload.put(("faces", p["id"]))
            places = {x["id"]: x for x in db.rows("SELECT * FROM places")}
            names = {x["id"]: x["name"] for x in db.rows("SELECT id, name FROM people")}
            for p in db.rows("SELECT p.* FROM photos p JOIN scans s ON s.id=p.scan_id WHERE s.ready=1 AND approved=1 AND deleted=0 AND upload_state IS NULL AND updated<?", limit):
                key = imaging.look_key(p) + meta.file_key(meta.bundle(p, places, names))
                if p["export_key"] != key and failed.get(p["id"]) != key:
                    try:
                        meta.export(p)
                    except Exception:
                        failed[p["id"]] = key
                        log.exception("Local export failed for photo %s", p["id"])
        except Exception:
            log.exception("Archiving failed")
        time.sleep(5)


def _find_scanners():
    """Search at startup, so the list is ready when the page is opened."""
    try:
        scanner.devices()
    except scanner.ScanError as e:
        log.warning("%s", e)


def _heal_tags():
    """v9: check all earlier uploads once for tags that were lost in Immich."""
    if db.setting("tags_checked", False) or not (config.IMMICH_URL and config.IMMICH_KEY):
        return
    for p in db.rows("SELECT id, immich_state FROM photos WHERE immich_id IS NOT NULL AND deleted=0"):
        db.update("photos", p["id"], immich_state={**p["immich_state"], "recheck": [time.time(), 2]})
    db.set_setting("tags_checked", True)


def _tidy_cache():
    """Full-resolution images for the large preview can always be made again."""
    for f in (*config.CACHE.glob("base-*.jpg"), *config.CACHE.glob("foto-*-full-*.jpg")):
        if time.time() - f.stat().st_mtime > 14 * 86400:
            f.unlink(missing_ok=True)


def _pull_in():
    """v14: older frames could stick far outside the scan. Uploaded photos are left alone."""
    for p in db.rows("SELECT p.id, box, s.width w, s.height h FROM photos p JOIN scans s ON s.id=p.scan_id WHERE deleted=0 AND immich_id IS NULL AND s.status='done'"):
        box = imaging.fit_page(p["box"], p["w"], p["h"])
        if box and box != p["box"]:
            db.update("photos", p["id"], box=box, updated=db.now())
            refresh_hash(p["id"])


def start():
    if not db.setting("cache_v15", False):  # images from deleted scans whose number may have been reused
        for f in (*config.CACHE.glob("foto-*.jpg"), *config.CACHE.glob("base-*.jpg")):
            f.unlink(missing_ok=True)
        db.set_setting("cache_v15", True)
    _tidy_cache()
    _heal_tags()
    people.refresh()
    db.execute("UPDATE scans SET status='failed', error=? WHERE status='scanning'", tr("Stopped because the program was restarted."))
    db.execute("UPDATE photos SET upload_state=NULL, upload_error=? WHERE upload_state IS NOT NULL", tr("The upload was interrupted. Try again."))
    shutil.rmtree(config.TMP, ignore_errors=True)
    config.TMP.mkdir()
    for s in db.rows("SELECT id FROM scans WHERE status='processing'"):
        _process.put(s["id"])
    _pull_in()
    for f in (_find_scanners, _process_loop, _upload_loop, _archive_loop):
        threading.Thread(target=f, daemon=True).start()
