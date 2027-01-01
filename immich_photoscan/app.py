import hashlib
import hmac
import html
import json
import math
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

import cv2
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __url__, __version__, config, db, i18n, imaging, immich, meta, people, scanner, worker
from .i18n import LANGUAGES, tr

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_):
    config.make_dirs()
    db.init()
    worker.start()
    yield


app = FastAPI(title="immich-photoscan", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# ---------- login ----------
def _secret():
    f = config.DATA / "session.key"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
        f.chmod(0o600)
    return f.read_text()


def _token():
    # Changes when the password changes
    return hmac.new(_secret().encode(), config.PASSWORD.encode(), hashlib.sha256).hexdigest()


@app.middleware("http")
async def guard(req: Request, nxt):
    path = req.url.path
    if config.PASSWORD and not (path in ("/login", "/api/login") or path.startswith("/static/")):
        if not hmac.compare_digest(req.cookies.get("fotoscan", "").encode(), _token().encode()):
            return JSONResponse({"detail": tr("Log in again.")}, 401) if path.startswith("/api/") else RedirectResponse("/login")
    r = await nxt(req)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    if path.startswith("/static/") or path in ("/", "/login"):
        r.headers["Cache-Control"] = "no-cache"
    return r


@app.exception_handler(scanner.ScanError)
@app.exception_handler(immich.ImmichError)
@app.exception_handler(ValueError)
async def known_error(_, e):
    return JSONResponse({"detail": str(e)}, 400)


class Login(BaseModel):
    password: str


@app.post("/api/login")
def login(b: Login):
    if not hmac.compare_digest(b.password.encode(), config.PASSWORD.encode()):
        time.sleep(1)
        raise HTTPException(401, tr("Wrong password."))
    r = JSONResponse({"ok": True})
    r.set_cookie("fotoscan", _token(), max_age=90 * 86400, httponly=True, samesite="strict")
    return r


def page(name):
    """An HTML page with every {{text}} translated."""
    s = (STATIC / name).read_text("utf-8").replace("{{LANG}}", i18n.lang())
    return HTMLResponse(re.sub(r"\{\{(.+?)\}\}", lambda m: html.escape(tr(m[1])), s))


@app.get("/login")
def login_page():
    return page("login.html")


@app.get("/")
def index():
    return page("index.html")


# ---------- helpers ----------
def get(table, i, extra=""):
    r = db.one(f"SELECT * FROM {table} WHERE id=? {extra}", i)
    if not r:
        raise HTTPException(404, tr("No longer exists."))
    return r


def photo(i):
    return get("photos", i, "AND deleted=0")


def open_scan(i):
    """The scan, if it is still being prepared. Otherwise crop and colours are locked."""
    s = get("scans", i, "AND status='done'")
    if s["ready"]:
        raise ValueError(tr("The scan has been sent to review. Take it back to preparation to edit it."))
    if worker.job["active"] and worker.job["parent"] == i:
        raise ValueError(tr("Wait until the scan has finished."))
    return s


def open_photo(i):
    p = photo(i)
    open_scan(p["scan_id"])
    return p


class Box(BaseModel):
    cx: float
    cy: float
    w: float = Field(ge=20, le=100000)
    h: float = Field(ge=20, le=100000)
    angle: float


def norm_box(b: Box, scan):
    if not all(math.isfinite(v) for v in b.model_dump().values()) or not (0 <= b.cx <= scan["width"] and 0 <= b.cy <= scan["height"]):
        raise ValueError(tr("The frame is outside the scan."))
    if b.w > 2 * max(scan["width"], scan["height"]) or b.h > 2 * max(scan["width"], scan["height"]):
        raise ValueError(tr("The frame is too large."))
    box = imaging.fit_page(b.model_dump(), scan["width"], scan["height"])
    if not box:
        raise ValueError(tr("The frame is outside the scan."))
    return {**box, "angle": b.angle if -180 <= b.angle < 180 else (b.angle + 180) % 360 - 180}


def born(p):
    """Makes an image address unique, even if a number has been reused at some point."""
    return hashlib.sha256(p["created"].encode()).hexdigest()[:6]


def views(ps):
    places = {p["id"]: p for p in db.rows("SELECT * FROM places")}
    names = {x["id"]: x["name"] for x in db.rows("SELECT id, name FROM people")}
    # Duplicates are found across all photos
    pool = [(x["id"], x["phash"]) for x in db.rows(
        "SELECT p.id, phash FROM photos p JOIN scans s ON s.id=p.scan_id WHERE s.ready=1 AND deleted=0 AND phash IS NOT NULL")]
    dusty = {s["id"] for s in db.rows("SELECT id FROM scans WHERE dust=1")}
    out, sizes = [], {s["id"]: (s["width"], s["height"]) for s in db.rows("SELECT id, width, height FROM scans WHERE width IS NOT NULL")}
    for p in ps:
        b = meta.bundle(p, places, names)
        t = b["taken"]
        dups = [i for i, h in pool if i != p["id"] and i not in p["dup_ok"] and p["phash"] and imaging.hash_distance(p["phash"], h) <= 8]
        out.append(dict(
            id=p["id"], scan_id=p["scan_id"], stack_id=p["stack_id"], box=p["box"], quarter=p["quarter"] % 4, adj={**imaging.ADJ, "dust": 0, **p["adj"]}, dust=p["scan_id"] in dusty,
            date=dict(prec=p["date_prec"], y=p["y"], m=p["m"], d=p["d"], circa=bool(p["circa"])), taken=t,
            description=p["description"], full_description=b["description"], place_id=p["place_id"], place=b["place"],
            faces=[dict(id=f["id"], person=f["person"], rect=r) for f, r in people.visible(p)], tags=p["tags"], album=p["album"], approved=bool(p["approved"]), skipped=p["skipped"], missing=meta.missing(p), key=f"{imaging.look_key(p)}-{born(p)}", empty=imaging.has_empty(p["box"], *sizes[p["scan_id"]]), cut=f"{people.cut_key(p)}{'-clean' if imaging.dusty(p) else ''}-{born(p)}", dups=dups,
            status=immich.state_of(p, b), error=p["upload_error"], immich_url=f"{config.IMMICH_URL}/photos/{p['immich_id']}" if p["immich_id"] and not p["immich_missing"] else None))
    return out


# ---------- status ----------
@app.get("/api/status")
def status():
    return dict(version=__version__, rev=db.rev(), job=worker.job, unprepared=db.one("SELECT COUNT(*) n FROM scans WHERE ready=0 AND status='done'")["n"], processing=db.one("SELECT COUNT(*) n FROM scans WHERE status='processing'")["n"])


@app.get("/api/lists")
def lists():
    """Everything the form needs: places, batches, recent choices and suggestions."""
    ps = db.rows("SELECT tags, album, date_prec, y, m, d, circa, date_set_at FROM photos WHERE deleted=0 ORDER BY COALESCE(date_set_at, created) DESC")
    dates, tags, albums = [], {}, {}
    for p in ps:
        if p["date_set_at"] and p["date_prec"] not in (None, "unknown"):
            v = dict(prec=p["date_prec"], y=p["y"], m=p["m"], d=p["d"], circa=bool(p["circa"]), text=meta.date_text(p, i18n.lang()))
            if v not in dates and len(dates) < 5:
                dates.append(v)
        for x in p["tags"]:
            tags[x] = 1
        if p["album"]:
            albums[p["album"]] = 1
    return dict(places=db.rows("SELECT * FROM places ORDER BY label COLLATE NOCASE"),
                recent_places=[x["id"] for x in db.rows("SELECT id FROM places WHERE used_at IS NOT NULL ORDER BY used_at DESC LIMIT 5")],
                recent_dates=dates, stacks=db.rows("SELECT * FROM stacks ORDER BY id DESC"),
                people=db.rows("SELECT id, name, birth, hidden, thumb, used_at, immich_id IS NOT NULL linked FROM people ORDER BY name COLLATE NOCASE"), tags=list(tags), albums=list(albums), required=meta.required(), immich=bool(config.IMMICH_URL and config.IMMICH_KEY))


# ---------- scanner ----------
@app.get("/api/scanners")
def scanners(refresh: bool = False):
    """key identifies a scanner even after it has been unplugged; used marks the one that scanned last."""
    last = db.one("SELECT device FROM scans WHERE device IS NOT NULL ORDER BY id DESC LIMIT 1")
    last = last and scanner.setting_key(last["device"])
    return [{**d, "key": scanner.setting_key(d["id"]), "used": scanner.setting_key(d["id"]) == last} for d in scanner.devices(refresh)]


@app.get("/api/scanners/options")
def scanner_options(device: str, source: Optional[str] = None):
    return scanner.options(device, source or None)


class ScanIn(BaseModel):
    device: str
    dpi: int
    source: Optional[str] = None
    stack_id: Optional[int] = None
    passes: Literal[1, 2, 4] = 1
    bright: bool = True


@app.post("/api/scans")
def scan_start(b: ScanIn):
    if b.device not in [d["id"] for d in scanner.devices()]:
        raise scanner.ScanError(tr("The scanner can no longer be found. Refresh the list."))
    if b.stack_id:
        get("stacks", b.stack_id)
    return {"id": worker.start_scan(b.device, b.dpi, b.source or None, b.stack_id, b.passes, b.bright)}


class FramesIn(BaseModel):
    dpi: int
    keep: int
    dust: bool = False


@app.post("/api/scans/{i}/frames")
def scan_frames(i: int, b: FramesIn):
    """Scan the frames on a preview one by one in high resolution."""
    get("scans", i, "AND status='done'")
    worker.start_frames(i, b.dpi, b.keep, b.dust)


@app.post("/api/scans/cancel")
def scan_cancel():
    worker.cancel_scan()


@app.get("/api/scans")
def scans():
    return db.rows("""SELECT s.*, (SELECT COUNT(*) FROM photos p WHERE p.scan_id=s.id AND p.deleted=0) photos
                      FROM scans s WHERE status!='cancelled' AND (ready=0 OR id IN (SELECT id FROM scans WHERE ready=1 ORDER BY id DESC LIMIT 40))
                      ORDER BY id DESC""")


@app.get("/api/scans/{i}")
def scan_get(i: int):
    return {**get("scans", i), "fill": imaging.fill_color(), "photos": views(db.rows("SELECT * FROM photos WHERE scan_id=? AND deleted=0 ORDER BY id", i))}


@app.get("/api/scans/{i}/preview.jpg")
def scan_preview(i: int):
    get("scans", i)
    if not imaging.preview_path(i).exists():
        raise HTTPException(404, tr("The image is not ready yet."))
    return FileResponse(imaging.preview_path(i), headers={"Cache-Control": "private, max-age=86400"})


class Ready(BaseModel):
    ready: bool


@app.post("/api/scans/{i}/ready")
def scan_ready(i: int, b: Ready):
    """Send the scan to review, or take it back to preparation."""
    with db.LOCK:
        if get("scans", i, "AND status='done'")["area"]:
            raise ValueError(tr("This is only a preview. Scan the frames first."))
        if b.ready and not db.one("SELECT id FROM photos WHERE scan_id=? AND deleted=0", i):
            raise ValueError(tr("There are no photos on the scan. Add a frame, or delete the scan."))
        if not b.ready and db.one("SELECT id FROM photos WHERE scan_id=? AND upload_state IS NOT NULL", i):
            raise ValueError(tr("Wait until the upload has finished."))
        db.update("scans", i, ready=int(b.ready))
    if b.ready:
        worker.find_faces(i)


def _untouched(i):
    if db.one("SELECT id FROM photos WHERE scan_id=? AND deleted=0 AND (approved=1 OR immich_id IS NOT NULL OR upload_state IS NOT NULL)", i):
        raise ValueError(tr("The scan has approved or uploaded photos, so photos cannot be found again on it."))


@app.post("/api/scans/{i}/redetect")
def redetect(i: int):
    open_scan(i)
    _untouched(i)
    db.execute("UPDATE photos SET deleted=1 WHERE scan_id=?", i)
    worker.detect(i)


@app.delete("/api/scans/{i}")
def scan_delete(i: int):
    """Deletes the original and its photos here. Immich is never touched."""
    s = get("scans", i)
    if s["status"] in ("scanning", "processing") or worker.job["active"] and worker.job["parent"] == i:
        raise ValueError(tr("Wait until the scan has finished."))
    if db.one("SELECT id FROM photos WHERE scan_id=? AND upload_state IS NOT NULL", i):
        raise ValueError(tr("Wait until the upload has finished."))
    worker.remove_scan(i)


@app.post("/api/scans/{i}/photos")
def photo_add(i: int, b: Box):
    s = open_scan(i)
    return {"id": worker.add_photo(s, norm_box(b, s), img=imaging.load_preview(i))}


class Adj(BaseModel):
    auto: int = Field(0, ge=0, le=100)
    shadows: int = Field(0, ge=-100, le=100)
    brightness: int = Field(0, ge=-100, le=100)
    contrast: int = Field(0, ge=-100, le=100)
    saturation: int = Field(0, ge=-100, le=100)
    warmth: int = Field(0, ge=-100, le=100)
    dust: int = Field(0, ge=0, le=1)


class PhotoState(BaseModel):
    id: int
    box: Box
    quarter: int
    adj: Adj


@app.put("/api/scans/{i}/state")
def scan_state(i: int, b: list[PhotoState]):
    """Undo/redo: put the frames back to an earlier state. Date, people and text are left alone."""
    with db.LOCK:
        s = open_scan(i)
        have = {p["id"]: p for p in db.rows("SELECT * FROM photos WHERE scan_id=?", i)}
        want = {x.id: x for x in b}
        if set(want) - set(have):
            raise ValueError(tr("The state belongs to another scan."))
        if any(p["upload_state"] for p in have.values()):
            raise ValueError(tr("Wait until the upload has finished."))
        new = {k: dict(box=norm_box(x.box, s), quarter=x.quarter % 4, adj=x.adj.model_dump()) for k, x in want.items()}
        for k, p in have.items():
            if k not in want:
                if not p["deleted"]:
                    photo_delete(k)
            elif p["deleted"] or any(p[f] != v for f, v in new[k].items()):
                db.update("photos", k, deleted=0, updated=db.now(), **new[k])
    for k in want:
        worker.refresh_hash(k)


@app.post("/api/scans/{i}/adjust")
def adjust_all(i: int, b: Adj):
    open_scan(i)
    for p in db.rows("SELECT id, adj FROM photos WHERE scan_id=? AND deleted=0", i):
        db.update("photos", p["id"], adj={**b.model_dump(), "dust": p["adj"].get("dust", 0)}, updated=db.now())
        worker.refresh_hash(p["id"])


# ---------- settings ----------
class Settings(BaseModel):
    adj: Optional[Adj] = None
    tags: Optional[list[str]] = Field(None, max_length=50)
    flip: Optional[dict[str, bool]] = None
    fill: Optional[Literal["white", "black"]] = None
    required: Optional[dict[Literal["date", "place", "people", "description"], Literal["", "yes", "unknown"]]] = None
    lang: Optional[Literal["en", "da", "de", "es", "fr"]] = None
    meta_lang: Optional[Literal["en", "da", "de", "es", "fr"]] = None
    scanner: Optional[dict[str, dict[Literal["brightness", "contrast"], int]]] = None


@app.get("/api/settings")
def settings():
    last = db.one("SELECT p.* FROM photos p JOIN scans s ON s.id=p.scan_id WHERE deleted=0 AND s.status='done' ORDER BY p.id DESC LIMIT 1")
    return dict(adj={**imaging.ADJ, **db.setting("adj", {})}, scanner=db.setting("scanner", {}), tags=db.setting("tags", []), flip=db.setting("flip", {}), fill=imaging.fill_color(), required=meta.required(), lang=i18n.lang(), meta_lang=i18n.meta_lang(), languages=LANGUAGES, sample=last["id"] if last else None)


@app.put("/api/settings")
def settings_save(b: Settings):
    if b.adj:
        db.set_setting("adj", b.adj.model_dump(exclude={"dust"}))
    if b.tags is not None:
        db.set_setting("tags", clean_list(b.tags))
    if b.flip is not None:
        db.set_setting("flip", {**db.setting("flip", {}), **b.flip})
    if b.lang:
        i18n.choose(lang=b.lang)
        # As long as nothing has been uploaded, the text in Immich simply follows the language of the app
        if not b.meta_lang and not db.one("SELECT id FROM photos WHERE immich_id IS NOT NULL LIMIT 1"):
            i18n.choose(meta_lang=b.lang)
    if b.meta_lang:
        i18n.choose(meta_lang=b.meta_lang)
    if b.required is not None:
        db.set_setting("required", meta.required() | b.required)
    if b.fill:
        db.set_setting("fill", b.fill)
    if b.scanner is not None:
        db.set_setting("scanner", {**db.setting("scanner", {}), **b.scanner})


@app.post("/api/settings/apply")
def settings_apply():
    """Use the default colours on everything that has not been prepared yet."""
    ids = db.rows("SELECT p.id, p.adj FROM photos p JOIN scans s ON s.id=p.scan_id WHERE deleted=0 AND s.ready=0 AND s.status='done'")
    for p in ids:
        db.update("photos", p["id"], adj={**db.setting("adj", {}), **({"dust": 1} if p["adj"].get("dust") else {})}, updated=db.now())
        worker.refresh_hash(p["id"])
    return {"count": len(ids)}


# ---------- photos ----------
@app.get("/api/photos")
def photos():
    """Only photos from prepared scans."""
    return views(db.rows("SELECT p.* FROM photos p JOIN scans s ON s.id=p.scan_id WHERE s.ready=1 AND deleted=0 ORDER BY p.id"))


class DateIn(BaseModel):
    prec: Optional[Literal["unknown", "year", "month", "day"]] = None
    y: Optional[int] = None
    m: Optional[int] = None
    d: Optional[int] = None
    circa: bool = False


class FaceIn(BaseModel):
    id: Optional[str] = Field(None, max_length=16)
    person: Optional[int] = None
    rect: Optional[tuple[float, float, float, float]] = None


def norm_faces(p, new):
    """Face boxes from the client. Unchanged ones keep their exact position, and cropped-out ones are remembered."""
    old = {f["id"]: f for f in p["faces"]}
    shown = {f["id"]: r for f, r in people.visible(p)}
    known = {x["id"] for x in db.rows("SELECT id FROM people")}
    out, taken, used = [], set(), {i for i in old if i not in shown}
    for f in new:
        if f.person is not None and f.person not in known:
            raise ValueError(tr("The person no longer exists. Reload the page."))
        if f.rect is None:
            if f.person is None or f.person in taken:
                continue
            box = None
        else:
            x, y, w, h = f.rect
            if not all(map(math.isfinite, f.rect)) or not (0 <= x < 1 and 0 <= y < 1 and 0.004 < w <= 1 and 0.004 < h <= 1):
                raise ValueError(tr("The box is outside the photo."))
            same = f.id in old and shown.get(f.id) and max(abs(a - b) for a, b in zip(shown[f.id], f.rect)) < 1e-4
            box = old[f.id]["box"] if same else people.to_scan(p, [x, y, min(w, 1 - x), min(h, 1 - y)])
        if f.person:
            taken.add(f.person)
        e = dict(id=f.id if f.id and f.id.isalnum() and f.id not in used else secrets.token_hex(4), person=f.person, box=box)
        if f.id in old and old[f.id].get("auto") and box == old[f.id]["box"] and not f.person:
            e["auto"] = True
        used.add(e["id"])
        out.append(e)
    boxed = {f["person"] for f in out if f["box"]}
    return [f for f in out if f["box"] or f["person"] not in boxed] + [f for f in p["faces"] if f["box"] and f["id"] not in shown]


class PhotoIn(BaseModel):
    box: Optional[Box] = None
    quarter: Optional[int] = None
    adj: Optional[Adj] = None
    date: Optional[DateIn] = None
    description: Optional[str] = Field(None, max_length=5000)
    place_id: Optional[int] = None
    faces: Optional[list[FaceIn]] = Field(None, max_length=200)
    tags: Optional[list[str]] = None
    album: Optional[str] = Field(None, max_length=200)
    approved: Optional[bool] = None
    skipped: Optional[list[Literal["place", "people", "description"]]] = None


def clean_list(v):
    return list(dict.fromkeys(x.strip()[:100] for x in v if x.strip()))


def field_names():
    return dict(date=tr("Date"), place=tr("Place"), people=tr("People"), description=tr("Description"))


@app.patch("/api/photos/{i}")
def photo_patch(i: int, b: PhotoIn):
    sent, v = b.model_fields_set, {}
    with db.LOCK:
        p = open_photo(i) if {"box", "adj"} & sent else photo(i)  # rotation is also allowed during review
        if "box" in sent and b.box:
            v["box"] = norm_box(b.box, get("scans", p["scan_id"]))
        if "quarter" in sent and b.quarter is not None:
            v["quarter"] = b.quarter % 4
        if "adj" in sent and b.adj:
            v["adj"] = b.adj.model_dump()
        if "date" in sent:
            dv = meta.check_date(b.date.model_dump() if b.date else None)
            if dv["date_base"] != p["date_base"]:
                dv["seq"] = worker.next_seq(dv["date_base"]) if dv["date_base"] else 0
            v |= dv | {"date_set_at": db.now()}
        if "description" in sent:
            v["description"] = (b.description or "").strip()
        if "place_id" in sent:
            if b.place_id:
                get("places", b.place_id)
                db.update("places", b.place_id, used_at=db.now())
            v["place_id"] = b.place_id
        if "faces" in sent:
            v["faces"] = norm_faces(p, b.faces or [])
            for x in {f["person"] for f in v["faces"] if f["person"]} - {f["person"] for f in p["faces"]}:
                db.update("people", x, used_at=db.now())
        if "tags" in sent:
            v["tags"] = clean_list(b.tags or [])
        if "album" in sent:
            v["album"] = (b.album or "").strip()
        # What is filled in is no longer unknown
        now = p | v
        skipped = set(p["skipped"] if b.skipped is None else b.skipped)
        skipped -= {k for k, on in dict(place=now["place_id"], people=any(f["person"] for f in now["faces"]), description=now["description"]).items() if on}
        if skipped != set(p["skipped"]):
            v["skipped"] = sorted(skipped)
        if b.approved is not None:
            if b.approved and not p["approved"] and (left := meta.missing(p | v)):
                raise ValueError(tr("Still missing: {list}.", list=", ".join(field_names()[k] for k in left)))
            v["approved"] = int(b.approved)
        elif p["approved"] and set(meta.missing(p | v)) - set(meta.missing(p)):
            v["approved"] = 0  # something required has been removed, so it has to be looked at again
        if v:
            db.update("photos", i, updated=db.now(), **v)
    if {"box", "quarter", "adj"} & sent:
        worker.refresh_hash(i)
    if "quarter" in sent and get("scans", p["scan_id"])["ready"]:
        people.find(i)
    return views([photo(i)])[0]


@app.delete("/api/photos/{i}")
def photo_delete(i: int):
    p = photo(i)
    if p["upload_state"]:
        raise ValueError(tr("Wait until the upload has finished."))
    if p["export_path"]:
        meta.remove_export(p["export_path"])
    db.update("photos", i, deleted=1, export_key=None, export_path=None)


class Ids(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=5000)


@app.post("/api/photos/delete")
def photos_delete(b: Ids):
    """Deletes photos here, all or none. What is in Immich stays there."""
    if any(photo(i)["upload_state"] for i in b.ids):
        raise ValueError(tr("Wait until the upload has finished."))
    for i in b.ids:
        photo_delete(i)


@app.post("/api/photos/restore")
def photos_restore(b: Ids):
    for i in b.ids:
        photo_restore(i)


@app.post("/api/photos/{i}/restore")
def photo_restore(i: int):
    get("photos", i)
    db.update("photos", i, deleted=0, updated=db.now())


def _refit(i, fn, nothing):
    p = open_photo(i)
    s = get("scans", p["scan_id"])
    prev = imaging.load_preview(s["id"])
    f = prev.shape[1] / s["width"]
    k = lambda b, f: {n: v if n == "angle" else v * f for n, v in b.items()}
    r = fn(prev, k(p["box"], f))
    r = r and imaging.fit_page(k(r, 1 / f), s["width"], s["height"])
    if not r:
        raise ValueError(nothing)
    db.update("photos", i, box=r, updated=db.now())
    worker.refresh_hash(i)
    return {"before": p["box"]}


@app.post("/api/photos/{i}/trim")
def photo_trim(i: int):
    return _refit(i, imaging.trim, tr("Found no border to trim."))


@app.post("/api/photos/{i}/cut-empty")
def photo_cut_empty(i: int):
    p = open_photo(i)
    s = get("scans", p["scan_id"])
    box = imaging.cut_empty(p["box"], s["width"], s["height"]) if imaging.has_empty(p["box"], s["width"], s["height"]) else None
    if not box:
        raise ValueError(tr("There are no empty corners to trim."))
    db.update("photos", i, box=box, updated=db.now())
    worker.refresh_hash(i)


@app.post("/api/photos/{i}/straighten")
def photo_straighten(i: int):
    return _refit(i, imaging.straighten, tr("Found no straight edges to follow. Turn the frame with the round handle."))


class Split(BaseModel):
    axis: Literal["x", "y"]


@app.post("/api/photos/{i}/split")
def photo_split(i: int, b: Split):
    p = open_photo(i)
    box, a = p["box"], math.radians(p["box"]["angle"])
    side = "w" if b.axis == "x" else "h"
    d = box[side] / 4
    ux, uy = (math.cos(a), math.sin(a)) if b.axis == "x" else (-math.sin(a), math.cos(a))
    s = get("scans", p["scan_id"])
    halves = [{**box, side: box[side] / 2, "cx": box["cx"] + n * d * ux, "cy": box["cy"] + n * d * uy} for n in (-1, 1)]
    one, two = (imaging.fit_page(x, s["width"], s["height"]) for x in halves)
    if not one or not two:
        raise ValueError(tr("The frame is too small to be split."))
    db.update("photos", i, box=one, updated=db.now())
    worker.refresh_hash(i)
    return {"id": worker.add_photo(get("scans", p["scan_id"]), two, like=p)}


@app.post("/api/photos/merge")
def photo_merge(b: Ids):
    ps = [open_photo(i) for i in dict.fromkeys(b.ids)]
    if len(ps) < 2 or len({p["scan_id"] for p in ps}) != 1:
        raise ValueError(tr("Select at least two frames on the same scan."))
    if any(p["immich_id"] or p["upload_state"] for p in ps[1:]):
        raise ValueError(tr("One of the frames has already been uploaded."))
    first = ps[0]
    a = math.radians(first["box"]["angle"])
    c, s = math.cos(a), math.sin(a)
    us, vs = [], []
    for p in ps:
        x, t = p["box"], math.radians(p["box"]["angle"])
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            px = x["cx"] + sx * x["w"] / 2 * math.cos(t) - sy * x["h"] / 2 * math.sin(t)
            py = x["cy"] + sx * x["w"] / 2 * math.sin(t) + sy * x["h"] / 2 * math.cos(t)
            us.append(px * c + py * s)
            vs.append(-px * s + py * c)
    u, v = (min(us) + max(us)) / 2, (min(vs) + max(vs)) / 2
    sc = get("scans", first["scan_id"])
    box = imaging.fit_page(dict(cx=u * c - v * s, cy=u * s + v * c, w=max(us) - min(us), h=max(vs) - min(vs), angle=first["box"]["angle"]), sc["width"], sc["height"])
    db.update("photos", first["id"], updated=db.now(), box=box)
    for p in ps[1:]:
        photo_delete(p["id"])
    worker.refresh_hash(first["id"])
    return {"id": first["id"]}


@app.post("/api/photos/{i}/not-duplicate")
def not_duplicate(i: int, b: Ids):
    with db.LOCK:
        db.update("photos", i, dup_ok=sorted({*photo(i)["dup_ok"], *b.ids}))
        for j in b.ids:
            if q := db.one("SELECT dup_ok FROM photos WHERE id=?", j):
                db.update("photos", j, dup_ok=sorted({*q["dup_ok"], i}))


_render = threading.Semaphore(4)


@app.get("/api/photos/{i}/image")
def photo_image(i: int, size: int = 400, full: bool = False):
    """The finished photo as a preview, or in the scan's own resolution with full."""
    if full:
        return _photo_full(i)
    size = min((s for s in (400, 1600) if s >= size), default=1600)
    p = get("photos", i)
    f = config.CACHE / f"foto-{i:06d}-{size}-{imaging.look_key(p)}.jpg"
    if not f.exists():
        with _render:
            im = imaging.shrink(imaging.render_preview(p, get("scans", p["scan_id"])["width"]), size)
            tmp = config.TMP / f"{secrets.token_hex(8)}.jpg"
            cv2.imwrite(str(tmp), im, [cv2.IMWRITE_JPEG_QUALITY, 88])
            for old in config.CACHE.glob(f"foto-{i:06d}-{size}-*.jpg"):
                old.unlink(missing_ok=True)
            tmp.replace(f)
    # The key in the address changes with every edit
    return FileResponse(f, headers={"Cache-Control": "private, max-age=31536000"})


_full = threading.Semaphore(1)  # a whole scan takes a lot of memory


def _photo_full(i):
    p = photo(i)
    f = config.CACHE / f"foto-{i:06d}-full-{imaging.look_key(p)}.jpg"
    if not f.exists():
        with _full:
            if not f.exists():
                tmp = config.TMP / f"{secrets.token_hex(8)}.jpg"
                cv2.imwrite(str(tmp), imaging.render_full(p), [cv2.IMWRITE_JPEG_QUALITY, 92])
                for old in config.CACHE.glob(f"foto-{i:06d}-full-*.jpg"):
                    old.unlink(missing_ok=True)
                tmp.replace(f)
    return FileResponse(f, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/photos/{i}/base")
def photo_base_info(i: int):
    """What the browser needs to calculate the colours itself."""
    p = photo(i)
    s = get("scans", p["scan_id"])
    return dict(size=people.photo_size(p), levels=imaging.preview_levels(p, s["width"])[::-1], outline=imaging.page_outline(p, s["width"], s["height"]), fill=imaging.fill_color())


@app.get("/api/photos/{i}/base.jpg")
def photo_base(i: int, full: bool = False):
    """The photo without colour adjustments and fill colour, which the browser adds itself; with full in the scan's own resolution."""
    p = photo(i)
    p = {**p, "adj": {"dust": 1} if imaging.dusty(p) else {}}
    name = f"base-{i:06d}-{'fuld' if full else 'lille'}"
    f = config.CACHE / f"{name}-{people.cut_key(p)}{'-clean' if p['adj'] else ''}.jpg"
    if not f.exists():
        with _full if full else _render:
            if not f.exists():
                im = imaging.render_full(p, False) if full else imaging.render_preview(p, get("scans", p["scan_id"])["width"], False)
                tmp = config.TMP / f"{secrets.token_hex(8)}.jpg"
                cv2.imwrite(str(tmp), im, [cv2.IMWRITE_JPEG_QUALITY, 95, cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444])
                for old in config.CACHE.glob(f"{name}-*.jpg"):
                    old.unlink(missing_ok=True)
                tmp.replace(f)
    return FileResponse(f, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/photos/{i}/try.jpg")
def photo_try(i: int, adj: str):
    """Trial image with other colours, without saving anything."""
    p = {**photo(i), "adj": Adj.model_validate_json(adj).model_dump()}
    with _render:
        im = imaging.shrink(imaging.render_preview(p, get("scans", p["scan_id"])["width"]), 900)
        ok, buf = cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return Response(buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/photos/{i}/file")
def photo_file(i: int):
    path, _ = meta.export(photo(i))
    return FileResponse(path, filename=path.name)


# ---------- people ----------
class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class LinkIn(BaseModel):
    target: Optional[int] = None


@app.get("/api/people")
def people_state():
    people.refresh()
    return dict(error=people.state["error"], unresolved=people.unresolved(), local=people.local())


@app.post("/api/people")
def person_add(b: PersonIn):
    name = " ".join(b.name.split())
    if not name:
        raise ValueError(tr("Enter a name."))
    return {"id": people.add(name, confirm=True)}


def local_person(i):
    """A person that can still be changed here. Once in Immich, that is where the name belongs."""
    x = get("people", i)
    if x["immich_id"]:
        raise ValueError(tr("{name} is already in Immich. Change the person there, and fetch people again.", name=x["name"]))
    if any(f["person"] == i for p in db.rows("SELECT faces FROM photos WHERE upload_state IS NOT NULL") for f in p["faces"]):
        raise ValueError(tr("Wait until the upload has finished."))
    return x


class RenameIn(PersonIn):
    both: bool = False


@app.put("/api/people/{i}")
def person_rename(i: int, b: RenameIn):
    """Correct a name. If someone else already has it, nothing is saved until the user has said whether it is the same person."""
    name = " ".join(b.name.split())
    if not name:
        raise ValueError(tr("Enter a name."))
    with db.LOCK:
        local_person(i)
        same = [x["id"] for x in db.rows("SELECT id, name FROM people WHERE id!=? ORDER BY immich_id IS NULL, id", i) if x["name"].casefold() == name.casefold()]
        if same and not b.both:
            return {"same": same[0]}
        db.update("people", i, name=name, confirm=1, lost=0)
    return {"same": None}


@app.delete("/api/people/{i}")
def person_delete(i: int):
    with db.LOCK:
        local_person(i)
        before = {p["id"]: meta.missing(p) for p in db.rows("SELECT * FROM photos WHERE approved=1")}
        people.remove(i)
        for p in db.rows("SELECT * FROM photos WHERE approved=1"):
            if set(meta.missing(p)) - set(before[p["id"]]):
                db.update("photos", p["id"], approved=0)


@app.post("/api/people/sync")
def people_sync():
    err = people.fetch()
    db.bump()
    if err:
        raise ValueError(err)
    return {"count": db.one("SELECT COUNT(*) n FROM people WHERE immich_id IS NOT NULL")["n"]}


@app.post("/api/people/{i}/link")
def person_link(i: int, b: LinkIn):
    """Link to a person from Immich, or confirm without a target that the person should be created."""
    get("people", i)
    if b.target:
        people.link(i, b.target)
    else:
        db.update("people", i, confirm=1)


@app.get("/api/people/{i}/thumb.jpg")
def person_thumb(i: int):
    f = people.thumbnail(i)
    if not f:
        raise HTTPException(404, tr("No image."))
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000"})


# ---------- places ----------
class Place(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


def _place(b, i=0):
    label = b.label.strip()
    if not label:
        raise ValueError(tr("Give the place a name."))
    if db.one("SELECT id FROM places WHERE label=? AND id!=?", label, i):
        raise ValueError(tr("There is already a place called {name}.", name=label))
    return dict(label=label, lat=round(b.lat, 6), lon=round(b.lon, 6))


@app.post("/api/places")
def place_add(b: Place):
    return {"id": db.insert("places", **_place(b))}


@app.put("/api/places/{i}")
def place_edit(i: int, b: Place):
    get("places", i)
    db.update("places", i, **_place(b, i))


@app.delete("/api/places/{i}")
def place_delete(i: int):
    if db.one("SELECT id FROM photos WHERE place_id=? AND deleted=0", i):
        raise ValueError(tr("The place is used by one or more photos."))
    db.execute("UPDATE photos SET place_id=NULL WHERE place_id=?", i)
    db.execute("DELETE FROM places WHERE id=?", i)


_geo, _geo_lock, _geo_last = None, threading.Lock(), [0.0]


@app.get("/api/geocode")
def geocode(q: str):
    global _geo
    q = " ".join(q.split())[:200]
    if not q:
        return []
    if not config.NOMINATIM:
        raise HTTPException(503, tr("The place search is turned off. Click on the map instead."))
    key, f = f"{i18n.lang()}:{q.casefold()}", config.CACHE / "places.json"
    with _geo_lock:
        if _geo is None:  # answers are kept, so the shared public server is never asked the same thing twice
            try:
                _geo = json.loads(f.read_text("utf-8"))
            except (OSError, ValueError):
                _geo = {}
        if key not in _geo:
            time.sleep(max(0, 1.1 - (time.time() - _geo_last[0])))  # the public server allows one lookup per second
            _geo_last[0] = time.time()
            try:
                r = httpx.get(config.NOMINATIM + "/search", params=dict(q=q, format="jsonv2", limit=6), timeout=10,
                              headers={"User-Agent": f"immich-photoscan/{__version__} (+{__url__})", "Accept-Language": i18n.lang()})
                r.raise_for_status()
                _geo[key] = [dict(name=x["display_name"], lat=float(x["lat"]), lon=float(x["lon"])) for x in r.json()]
            except (httpx.HTTPError, ValueError, KeyError):
                raise HTTPException(502, tr("The place search is not responding. Click on the map instead."))
            f.write_text(json.dumps(_geo, ensure_ascii=False), "utf-8")
        return _geo[key]


# ---------- batches ----------
class Stack(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    date: Optional[DateIn] = None
    place_id: Optional[int] = None
    people: list[int] = []
    tags: list[str] = []
    album: str = ""
    adj: Optional[Adj] = None


def _stack(b, i=0):
    name = b.name.strip()
    if not name:
        raise ValueError(tr("Give the batch a name."))
    if db.one("SELECT id FROM stacks WHERE name=? AND id!=?", name, i):
        raise ValueError(tr("There is already a batch with that name."))
    date = b.date.model_dump() if b.date and b.date.prec else None
    meta.check_date(date)
    d = dict(date=date, place_id=b.place_id, people=list(dict.fromkeys(b.people)), tags=clean_list(b.tags), album=b.album.strip())
    if b.adj:
        d["adj"] = b.adj.model_dump(exclude={"dust"})
    return dict(name=name, defaults=d)


@app.post("/api/stacks")
def stack_add(b: Stack):
    return {"id": db.insert("stacks", created=db.now(), **_stack(b))}


@app.put("/api/stacks/{i}")
def stack_edit(i: int, b: Stack):
    get("stacks", i)
    db.update("stacks", i, **_stack(b, i))


# ---------- Immich ----------
@app.get("/api/immich/test")
def immich_test():
    return immich.test()


class UploadIn(BaseModel):
    ids: list[int]
    tags: list[str] = Field([], max_length=50)


@app.post("/api/immich/upload")
def immich_upload(b: UploadIn):
    immich.client().close()  # gives a clear error right away if the setup is missing
    return {"queued": worker.queue_upload(b.ids, clean_list(b.tags))}


@app.post("/api/immich/check")
def immich_check():
    return immich.check()


app.mount("/static", StaticFiles(directory=STATIC), name="static")
