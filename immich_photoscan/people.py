"""People and faces.

A person has a local id and at most one Immich id. Photos and batches point to the local id, so
merging in Immich only has to be handled here.

A face on a photo is {id, person, box, auto}. box is {cx, cy, w, h, angle} in raw scan
pixels, so it holds when the photo is cropped or rotated. Without a box the person is included without a face box.
"""
import hashlib
import logging
import math
import secrets
import threading
import time

from . import config, db, imaging, immich
from .i18n import tr

log = logging.getLogger("immich-photoscan")
_sync = threading.Lock()
state = {"at": 0.0, "error": None}


# ---------- geometry ----------
def photo_size(p):
    w, h = max(1, round(p["box"]["w"])), max(1, round(p["box"]["h"]))
    return (h, w) if p["quarter"] % 2 else (w, h)


def to_photo(p, box):
    """Raw scan -> [x, y, w, h] as fractions of the finished photo. None if the centre has been cropped away."""
    b, q = p["box"], p["quarter"] % 4
    t = math.radians(b["angle"])
    dx, dy = box["cx"] - b["cx"], box["cy"] - b["cy"]
    x, y = dx * math.cos(t) + dy * math.sin(t), -dx * math.sin(t) + dy * math.cos(t)
    for _ in range(q):
        x, y = -y, x
    W, H = photo_size(p)
    turned = round((b["angle"] - 90 * q - box["angle"]) / 90) % 2
    w, h = (box["h"], box["w"]) if turned else (box["w"], box["h"])
    x, y = x / W + 0.5, y / H + 0.5
    if not (0 <= x <= 1 and 0 <= y <= 1):
        return None
    x1, y1, x2, y2 = max(0, x - w / W / 2), max(0, y - h / H / 2), min(1, x + w / W / 2), min(1, y + h / H / 2)
    return [round(v, 5) for v in (x1, y1, x2 - x1, y2 - y1)]


def to_scan(p, rect):
    b, q = p["box"], p["quarter"] % 4
    W, H = photo_size(p)
    x, y = (rect[0] + rect[2] / 2 - 0.5) * W, (rect[1] + rect[3] / 2 - 0.5) * H
    for _ in range(q):
        x, y = y, -x
    t = math.radians(b["angle"])
    return dict(cx=b["cx"] + x * math.cos(t) - y * math.sin(t), cy=b["cy"] + x * math.sin(t) + y * math.cos(t),
                w=rect[2] * W, h=rect[3] * H, angle=b["angle"] - 90 * q)


def iou(a, b):
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    i = max(0, w) * max(0, h)
    return i / max(1e-9, a[2] * a[3] + b[2] * b[3] - i)


def visible(p):
    """(face, extract) for what is included in the finished photo."""
    for f in p["faces"]:
        if not f["box"]:
            yield f, None
        elif r := to_photo(p, f["box"]):
            yield f, r


# ---------- find faces ----------
def cut_key(p):
    """Changes when the crop changes, so faces are searched for again."""
    return hashlib.sha256(repr([sorted(p["box"].items()), p["quarter"] % 4]).encode()).hexdigest()[:12]


def find(photo_id):
    """Suggest face boxes. Named and hand-drawn boxes are left alone, and deleted suggestions do not come back."""
    p = db.one("SELECT p.*, s.width sw FROM photos p JOIN scans s ON s.id=p.scan_id WHERE p.id=?", photo_id)
    key = cut_key(p)
    if p["faces_key"] == key:
        return
    found = imaging.faces(imaging.render_preview({**p, "adj": {}}, p["sw"]))
    with db.LOCK:
        p = db.one("SELECT * FROM photos WHERE id=?", photo_id)
        keep = [f for f in p["faces"] if f["person"] or not f.get("auto")]
        have = [r for f in keep if f["box"] and (r := to_photo(p, f["box"]))]
        new = [dict(id=secrets.token_hex(4), person=None, box=to_scan(p, r), auto=True) for r in found if all(iou(r, h) < 0.25 for h in have)]
        db.update("photos", photo_id, faces=keep + new, faces_key=key)


# ---------- local people ----------
def add(name, confirm=False):
    return db.insert("people", name=name, confirm=int(confirm))


def _replace(old, new):
    """Make everything that points to old point to new."""
    with db.LOCK:
        for p in db.rows("SELECT id, faces FROM photos WHERE faces LIKE '%\"person\"%'"):
            if any(f["person"] == old for f in p["faces"]):
                out, loose = [], set()
                for f in p["faces"]:
                    f = {**f, "person": new if f["person"] == old else f["person"]}
                    if not f["box"]:
                        if f["person"] in loose:
                            continue
                        loose.add(f["person"])
                    out.append(f)
                db.update("photos", p["id"], faces=out)
        for s in db.rows("SELECT * FROM stacks"):
            if old in s["defaults"].get("people", []):
                ids = dict.fromkeys(new if i == old else i for i in s["defaults"]["people"])
                db.update("stacks", s["id"], defaults={**s["defaults"], "people": list(ids)})
        o, n = (db.one("SELECT used_at FROM people WHERE id=?", i) for i in (old, new))
        db.update("people", new, used_at=max(filter(None, (o["used_at"], n["used_at"])), default=None))
        db.execute("DELETE FROM people WHERE id=?", old)


def link(person_id, target_id):
    """Say that a local person is the same as another one, normally one that exists in Immich."""
    a, b = (db.one("SELECT * FROM people WHERE id=?", i) for i in (person_id, target_id))
    if not a or not b or a["immich_id"] or person_id == target_id:
        raise ValueError(tr("The people cannot be linked."))
    _replace(person_id, target_id)


def remove(person_id):
    """Delete a local person. Face boxes stay, but without a name."""
    with db.LOCK:
        for p in db.rows("SELECT id, faces FROM photos"):
            if any(f["person"] == person_id for f in p["faces"]):
                db.update("photos", p["id"], updated=db.now(), faces=[{**f, "person": None} if f["person"] == person_id else f for f in p["faces"] if f["box"] or f["person"] != person_id])
        for s in db.rows("SELECT * FROM stacks"):
            if person_id in s["defaults"].get("people", []):
                db.update("stacks", s["id"], defaults={**s["defaults"], "people": [i for i in s["defaults"]["people"] if i != person_id]})
        db.execute("DELETE FROM people WHERE id=?", person_id)


def local():
    """People who only exist here, with the number of photos they are on."""
    n = {}
    for p in db.rows("SELECT faces FROM photos WHERE deleted=0"):
        for i in {f["person"] for f in p["faces"] if f["person"]}:
            n[i] = n.get(i, 0) + 1
    return [dict(id=x["id"], name=x["name"], photos=n.get(x["id"], 0)) for x in db.rows("SELECT id, name FROM people WHERE immich_id IS NULL ORDER BY name COLLATE NOCASE")]


def used_ids():
    ids = {f["person"] for p in db.rows("SELECT faces FROM photos WHERE deleted=0") for f in p["faces"] if f["person"]}
    return ids | {i for s in db.rows("SELECT defaults FROM stacks") for i in s["defaults"].get("people", [])}


def unresolved():
    """People in use that the user has to decide on before upload."""
    everyone = db.rows("SELECT * FROM people")
    used, by_name = used_ids(), {}
    for x in everyone:
        if x["immich_id"]:
            by_name.setdefault(x["name"].casefold(), []).append(x["id"])
    out = []
    for x in everyone:
        if x["id"] in used and not x["immich_id"] and not x["confirm"]:
            hits = by_name.get(x["name"].casefold(), [])
            if hits or x["lost"]:
                out.append(dict(id=x["id"], name=x["name"], lost=bool(x["lost"]), candidates=hits))
    return out


# ---------- Immich ----------
def fetch():
    """Fetch people from Immich and bring the local list in line."""
    with _sync:
        try:
            with immich.client() as c:
                seen, page = {}, 1
                while True:
                    r = immich.call(c, "GET", "/people", params=dict(withHidden="true", page=page, size=500)).json()
                    seen |= {x["id"]: x for x in r["people"]}
                    if not r.get("hasNextPage"):
                        break
                    page += 1
                # The list leaves out people without photos, so ask for them one by one
                for x in db.rows("SELECT * FROM people WHERE immich_id IS NOT NULL"):
                    if x["immich_id"] not in seen:
                        r = immich.call(c, "GET", f"/people/{x['immich_id']}", allow=(400, 404))
                        if r.is_success:
                            seen[x["immich_id"]] = r.json()
            _apply(seen)
            state.update(at=time.time(), error=None)
        except immich.ImmichError as e:
            state.update(at=time.time(), error=str(e))
    return state["error"]


def _apply(seen):
    with db.LOCK:
        local = {x["immich_id"]: x for x in db.rows("SELECT * FROM people WHERE immich_id IS NOT NULL")}
        for i, x in seen.items():
            v = dict(name=(x.get("name") or "").strip(), birth=(x.get("birthDate") or "")[:10] or None, hidden=int(bool(x.get("isHidden"))),
                     thumb=hashlib.sha256(f"{x.get('updatedAt')}{x.get('thumbnailPath')}".encode()).hexdigest()[:8])
            old = local.pop(i, None)
            if not v["name"]:
                if old:  # the name has been removed in Immich; keep the one we know
                    v["name"] = old["name"]
                else:
                    continue
            if old is None:
                db.insert("people", immich_id=i, **v)
            elif any(old[k] != n for k, n in v.items()):
                db.update("people", old["id"], **v)
        for x in local.values():  # deleted or merged with someone else
            db.update("people", x["id"], immich_id=None, lost=1, confirm=0)
            hits = db.rows("SELECT id FROM people WHERE immich_id IS NOT NULL AND name=? COLLATE NOCASE", x["name"])
            if len(hits) == 1:
                _replace(x["id"], hits[0]["id"])
        used = used_ids()
        for x in db.rows("SELECT id FROM people WHERE immich_id IS NULL AND lost=1"):
            if x["id"] not in used:
                db.execute("DELETE FROM people WHERE id=?", x["id"])


def refresh(max_age=600):
    """Fetch in the background if the list is old."""
    if config.IMMICH_URL and config.IMMICH_KEY and time.time() - state["at"] > max_age and not _sync.locked():
        state["at"] = time.time()
        threading.Thread(target=lambda: (fetch(), db.bump()), daemon=True).start()


def immich_id(c, person_id):
    """The person's id in Immich. Creates the person when it is certain that they are new."""
    x = db.one("SELECT * FROM people WHERE id=?", person_id)
    if x["immich_id"]:
        return x["immich_id"]
    if any(u["id"] == person_id for u in unresolved()):
        raise immich.ImmichError(tr("{name} needs to be linked to a person in Immich. Choose under Settings → People.", name=x["name"]))
    if time.time() - state["at"] > 120 or state["error"]:  # never create anything from an old list
        if err := fetch():
            raise immich.ImmichError(err)
        return immich_id(c, person_id)
    i = immich.call(c, "POST", "/people", json={"name": x["name"]}).json()["id"]
    db.update("people", person_id, immich_id=i, lost=0)
    return i


def _rect(f):
    W, H = max(1, f["imageWidth"]), max(1, f["imageHeight"])
    return [f["boundingBoxX1"] / W, f["boundingBoxY1"] / H, (f["boundingBoxX2"] - f["boundingBoxX1"]) / W, (f["boundingBoxY2"] - f["boundingBoxY1"]) / H]


def push(c, asset, faces, size, before):
    """Bring the faces on an image in Immich in line with ours. before is what we last sent.

    Immich finds faces itself in the background. If one of them overlaps ours, it gets the name, because it
    has an embedding that recognition learns from; a redundant manual box is deleted."""
    if not faces and not before:
        return []
    have = immich.call(c, "GET", "/faces", params={"id": asset}).json()
    for f in have:
        f["rect"] = _rect(f)
    free, sent = {f["id"]: f for f in have}, []
    for f in faces:
        who = immich_id(c, f["person"])
        hits = sorted((x for x in free.values() if iou(x["rect"], f["rect"]) > 0.4),
                      key=lambda x: (x.get("sourceType") == "machine-learning", iou(x["rect"], f["rect"])), reverse=True)
        if hits:
            best = hits[0]
            if (best.get("person") or {}).get("id") != who:
                immich.call(c, "PUT", f"/faces/{who}", json={"id": best["id"]})
            for x in hits[1:]:
                if x.get("sourceType") == "manual":
                    immich.call(c, "DELETE", f"/faces/{x['id']}", json={"force": True})
                    del free[x["id"]]
            del free[best["id"]]
        else:
            x, y, w, h = f["rect"]
            immich.call(c, "POST", "/faces", json=dict(assetId=asset, personId=who, imageWidth=size[0], imageHeight=size[1], x=round(x * size[0]), y=round(y * size[1]),
                                                      width=max(1, round(w * size[0])), height=max(1, round(h * size[1]))))
        sent.append(dict(rect=f["rect"], who=who))
    # Removed or moved on our side since last time. Faces others have named in Immich are left alone.
    for b in before:
        for x in list(free.values()):
            if iou(x["rect"], b["rect"]) > 0.4 and (x.get("person") or {}).get("id") == b["who"]:
                immich.call(c, "DELETE", f"/faces/{x['id']}", json={"force": x.get("sourceType") == "manual"})
                del free[x["id"]]
    return sent


def thumbnail(person_id):
    x = db.one("SELECT * FROM people WHERE id=?", person_id)
    if not x or not x["immich_id"]:
        return None
    f = config.CACHE / f"person-{x['immich_id']}-{x['thumb'] or 0}.jpg"
    if not f.exists():
        with immich.client() as c:
            r = immich.call(c, "GET", f"/people/{x['immich_id']}/thumbnail", allow=(400, 404))
        if not r.is_success or not r.headers.get("content-type", "").startswith("image/"):
            return None
        for old in config.CACHE.glob(f"person-{x['immich_id']}-*.jpg"):
            old.unlink(missing_ok=True)
        tmp = config.TMP / f"{secrets.token_hex(8)}.jpg"
        tmp.write_bytes(r.content)
        tmp.replace(f)
    return f
