"""Date, description, tags and the finished local files (JPEG + XMP)."""
import calendar
import hashlib
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import cv2

from . import config, db, imaging, people
from .i18n import WRITTEN, meta_lang, tr



def check_date(d):
    """Validate {prec,y,m,d,circa}; returns column values."""
    if not d or not d.get("prec"):
        return dict(date_prec=None, y=None, m=None, d=None, circa=0, date_base=None)
    prec = d["prec"]
    if prec == "unknown":
        return dict(date_prec=prec, y=None, m=None, d=None, circa=0, date_base=None)
    if prec not in ("year", "month", "day"):
        raise ValueError(tr("Unknown date type"))
    y = int(d.get("y") or 0)
    m = int(d.get("m") or 0) if prec != "year" else None
    day = int(d.get("d") or 0) if prec == "day" else None
    if not 1826 <= y <= datetime.now().year:
        raise ValueError(tr("The year must be between 1826 and this year"))
    if m is not None and not 1 <= m <= 12:
        raise ValueError(tr("Invalid month"))
    if day is not None and not 1 <= day <= calendar.monthrange(y, m)[1]:
        raise ValueError(tr("The date does not exist"))
    return dict(date_prec=prec, y=y, m=m, d=day, circa=int(bool(d.get("circa"))), date_base=f"{y:04d}-{m or 1:02d}-{day or 1:02d}")


def date_text(p, lang=None):
    """The date in words, in the language used for Immich unless another is given."""
    if p["date_prec"] in (None, "unknown"):
        return ""
    w = WRITTEN[lang or meta_lang()]
    m = w["months"].split()[p["m"] - 1] if p["m"] else ""
    s = w["day"].format(d=w.get("first", 1) if p["d"] == 1 else p["d"], m=m, y=p["y"]) if p["d"] else w["month"].format(m=m, y=p["y"]) if m else str(p["y"])
    if p["circa"]:
        s = w["circa"].format(s=s)
    return s[0].upper() + s[1:]


# What has to be filled in before a photo can be approved. "yes": always, "unknown": or be marked as unknown.
REQUIRED = {"date": "unknown", "place": "", "people": "", "description": ""}


def required():
    return {**REQUIRED, **db.setting("required", {})}


def missing(p):
    """The required fields that are neither filled in nor, where it is allowed, marked as unknown."""
    filled = dict(date=p["date_prec"] not in (None, "unknown"), place=p["place_id"], people=any(f["person"] for f in p["faces"]), description=p["description"].strip())
    unknown = set(p["skipped"]) | ({"date"} if p["date_prec"] == "unknown" else set())
    return [k for k, rule in required().items() if rule and not filled[k] and not (rule == "unknown" and k in unknown)]


def taken(p):
    """Noon + one minute per photo with the same date, so the order is kept."""
    if not p["date_base"]:
        return None
    n = p["seq"]
    t = datetime.fromisoformat(p["date_base"]) + timedelta(hours=12, minutes=n % 700, seconds=n // 700)
    off = t.replace(tzinfo=ZoneInfo(config.TIMEZONE)).utcoffset()
    # Before standard time (1890s) the zone has odd seconds; use a whole hour.
    if off.total_seconds() % 900:
        off = timedelta(hours=round(off.total_seconds() / 3600))
    return t.replace(tzinfo=timezone(off))


def description(p):
    return ". ".join(x for x in (date_text(p), p["description"].strip()) if x)


def upload_tags(have, templates, stack, day):
    """The photo's tags plus those given at upload. {date} is the day of upload, {batch} the name of the batch.

    A photo keeps the date from the first time, so a later edit does not give it two dates."""
    out = list(have)
    for t in templates:
        t = t.replace("{stak}", "{batch}").replace("{dato}", "{date}")  # names used before v18
        if "{batch}" in t:
            if not stack:
                continue
            t = t.replace("{batch}", stack.replace("/", "-"))
        if "{date}" in t:
            shape = re.compile(r"\d{4}-\d\d-\d\d".join(re.escape(x) for x in t.split("{date}")), re.I)
            if any(shape.fullmatch(x) for x in out):
                continue
            t = t.replace("{date}", day)
        if t.casefold() not in (x.casefold() for x in out):
            out.append(t)
    return out


def all_tags(p, place, loose):
    clean = lambda s: s.replace("/", "-").replace("|", "-").strip()
    w = WRITTEN[meta_lang()]
    t = [f"{w['people']}/{clean(x)}" for x in loose]
    if place:
        t.append(f"{w['places']}/{clean(place['label'])}")
    t += [x.replace("|", "-").strip(" /") for x in p["tags"]]
    if p["date_prec"] == "unknown":
        t.append(w["unknown"])
    return list(dict.fromkeys(x for x in t if x))


def bundle(p, places=None, names=None):
    """Everything written to the file and sent to Immich."""
    if names is None:
        names = {x["id"]: x["name"] for x in db.rows("SELECT id, name FROM people")} if p["faces"] else {}
    faces = []
    for f, rect in people.visible(p):
        if rect and f["person"] in names:
            faces.append(dict(person=f["person"], name=names[f["person"]], rect=rect))
    boxed = {f["person"] for f in faces}
    loose = [names[f["person"]] for f in p["faces"] if not f["box"] and f["person"] in names and f["person"] not in boxed]
    pl = None
    if p["place_id"]:
        pl = places.get(p["place_id"]) if places is not None else db.one("SELECT * FROM places WHERE id=?", p["place_id"])
    t = taken(p)
    out = dict(taken=t.isoformat() if t else None, description=description(p), lat=pl["lat"] if pl else None,
                lon=pl["lon"] if pl else None, place=pl["label"] if pl else None, tags=all_tags(p, pl, loose), album=p["album"].strip())
    if faces:  # only when there are any, so older uploads do not look changed
        out["faces"] = faces
    return out


def meta_key(b):
    """Changes when Immich has to be updated. Immich already knows about a new name for a person with a box."""
    if b.get("faces"):
        b = {**b, "faces": [{k: v for k, v in f.items() if k != "name"} for f in b["faces"]]}
    return hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()[:16]


def file_key(b):
    """Changes when the local file has to be written again."""
    return meta_key({**b, "album": "", "tags": b["tags"] + ["@" + f["name"] for f in b.get("faces", [])]})


def _struct(s):
    """Escape text for ExifTool's structure format."""
    s = re.sub(r"([|,\]}])", r"|\1", s)
    return "|" + s if s[:1] in "[{ " else s


def _exiftool(*args):
    r = subprocess.run(["exiftool", "-q", "-m", "-n", "-charset", "UTF8", *args], capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise RuntimeError("ExifTool: " + (r.stderr.strip() or tr("unknown error"))[:300])


def xmp_args(b, size):
    a = [f"-XMP-digiKam:TagsList={t}" for t in b["tags"]]
    a += [f"-XMP-lr:HierarchicalSubject={t.replace('/', '|')}" for t in b["tags"]]
    # Immich makes tags from the two above, but not from Subject. People with a box therefore only go here.
    names = [t.split("/")[-1] for t in b["tags"]] + [f["name"] for f in b.get("faces", [])]
    a += [f"-XMP-dc:Subject={n}" for n in dict.fromkeys(names)]
    if b.get("faces"):
        regions = ",".join("{Area={X=%.5f,Y=%.5f,W=%.5f,H=%.5f,Unit=normalized},Name=%s,Type=Face}" % (x + w / 2, y + h / 2, w, h, _struct(f["name"]))
                           for f in b["faces"] for x, y, w, h in [f["rect"]])
        a.append("-XMP-mwg-rs:RegionInfo={AppliedToDimensions={W=%d,H=%d,Unit=pixel},RegionList=[%s]}" % (*size, regions))
    if b["description"]:
        a += [f"-XMP-dc:Description={b['description']}", f"-XMP-tiff:ImageDescription={b['description']}"]
    if b["taken"]:
        t = datetime.fromisoformat(b["taken"])
        s = t.strftime("%m:%d %H:%M:%S")
        off = b["taken"][-6:]
        a += [f"-XMP-exif:DateTimeOriginal={t.year:04d}:{s}{off}", f"-XMP-photoshop:DateCreated={t.year:04d}:{s}{off}"]
    if b["lat"] is not None:
        a += [f"-XMP-exif:GPSLatitude={b['lat']}", f"-XMP-exif:GPSLongitude={b['lon']}", f"-XMP-iptcCore:Location={b['place']}"]
    return a or ["-XMP-xmp:CreatorTool=immich-photoscan"]


def exif_args(b, dpi):
    # No OffsetTimeOriginal: ExifTool would build SubSecDateTimeOriginal, which Immich
    # prefers, so a date corrected later in the sidecar could be overruled.
    a = [f"-XResolution={dpi}", f"-YResolution={dpi}", "-ResolutionUnit=2"]
    if b["description"]:
        a.append(f"-EXIF:ImageDescription={b['description']}")
    if b["taken"]:
        t = datetime.fromisoformat(b["taken"])
        a.append(f"-EXIF:DateTimeOriginal={t.year:04d}:{t:%m:%d %H:%M:%S}")
    if b["lat"] is not None:
        a += [f"-GPSLatitude={abs(b['lat'])}", f"-GPSLatitudeRef={'N' if b['lat'] >= 0 else 'S'}",
              f"-GPSLongitude={abs(b['lon'])}", f"-GPSLongitudeRef={'E' if b['lon'] >= 0 else 'W'}"]
    return a


def export(p):
    """Write the finished JPEG + XMP if it is missing or out of date."""
    b = bundle(p)
    key = imaging.look_key(p) + file_key(b)
    size = people.photo_size(p)
    if p["export_key"] == key and p["export_path"] and (config.EXPORT / p["export_path"]).exists():
        return config.EXPORT / p["export_path"], b
    if p["y"]:
        folder, stem = str(p["y"]), f"{p['y']}" + (f"-{p['m']:02d}" if p["m"] else "") + (f"-{p['d']:02d}" if p["d"] else "")
    else:
        folder = stem = WRITTEN[meta_lang()]["undated"]
    rel = f"{folder}/{stem}_{WRITTEN[meta_lang()]['photo']}-{p['id']:06d}.jpg"
    dest = config.EXPORT / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp, tmpx = config.TMP / f"export-{p['id']}.jpg", config.TMP / f"export-{p['id']}.xmp"
    tmp.unlink(missing_ok=True)
    tmpx.unlink(missing_ok=True)
    if not cv2.imwrite(str(tmp), imaging.render_full(p),
                       [cv2.IMWRITE_JPEG_QUALITY, config.JPEG_QUALITY, cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]):
        raise RuntimeError(tr("Could not write JPEG"))
    dpi = db.one("SELECT dpi FROM scans WHERE id=?", p["scan_id"])["dpi"] or 300
    _exiftool("-overwrite_original", *exif_args(b, dpi), *xmp_args(b, size), str(tmp))
    _exiftool(*xmp_args(b, size), "-o", str(tmpx))
    tmp.replace(dest)
    tmpx.replace(dest.with_name(dest.name + ".xmp"))
    if p["export_path"] and p["export_path"] != rel:
        remove_export(p["export_path"])
    db.update("photos", p["id"], export_path=rel, export_key=key)
    return dest, b


def remove_export(rel):
    f = config.EXPORT / rel
    f.unlink(missing_ok=True)
    f.with_name(f.name + ".xmp").unlink(missing_ok=True)
