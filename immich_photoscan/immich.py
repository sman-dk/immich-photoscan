"""Immich client. Works with both v2/v3 (PUT /assets/{id}) and v4 (PATCH)."""
import time
from datetime import datetime, timezone

import httpx

from . import config, db, imaging, meta, people
from .i18n import tr


class ImmichError(Exception):
    pass


def client():
    if not (config.IMMICH_URL and config.IMMICH_KEY):
        raise ImmichError(tr("Immich has not been set up. Fill in IMMICH_URL and IMMICH_API_KEY in .env."))
    return httpx.Client(base_url=config.IMMICH_URL + "/api", headers={"x-api-key": config.IMMICH_KEY, "Accept": "application/json"},
                        timeout=httpx.Timeout(180, connect=10))


def call(c, method, path, allow=(), **kw):
    try:
        r = c.request(method, path, **kw)
    except httpx.HTTPError as e:
        raise ImmichError(tr("No connection to Immich ({error}).", error=type(e).__name__))
    if r.is_success or r.status_code in allow:
        return r
    try:
        msg = r.json().get("message")
        msg = "; ".join(map(str, msg)) if isinstance(msg, list) else str(msg)
    except Exception:
        msg = r.text[:200]
    if r.status_code == 401:
        msg = tr("The API key was rejected.")
    raise ImmichError(tr("Immich answered {code}: {message}", code=r.status_code, message=msg))


def test():
    with client() as c:
        v = call(c, "GET", "/server/version").json()
        call(c, "GET", "/albums")
        return dict(version=f"{v['major']}.{v['minor']}.{v['patch']}", url=config.IMMICH_URL)


def state_of(p, b):
    """Status for the upload page. b is meta.bundle(p)."""
    if p["upload_state"]:
        return p["upload_state"]
    if p["upload_error"]:
        return "failed"
    if not p["immich_id"]:
        return "new"
    if p["immich_missing"]:
        return "missing"
    s = p["immich_state"]
    return "uploaded" if s.get("render") == imaging.render_key(p) and s.get("meta") == meta.meta_key(b) else "changed"


def _bulk(r):
    bad = [x for x in r.json() if not x.get("success") and x.get("error") not in ("duplicate", "not_found")]
    if bad:
        raise ImmichError(f"Immich: {bad[0].get('errorMessage') or bad[0].get('error')}")


def _tag_ids(c, tags):
    return [t["id"] for t in call(c, "PUT", "/tags", json={"tags": tags}).json()] if tags else []


def _tags(c, now, want, before):
    """Correct tags based on what is actually on the image in Immich, not what we think we sent.

    Immich replaces all tags when it re-reads metadata in the background, so a new tag can get lost."""
    have = {t["value"] for t in now["tags"]} if "tags" in now else set(before)
    for t in _tag_ids(c, [t for t in want if t not in have]):
        _bulk(call(c, "PUT", f"/tags/{t}/assets", json={"ids": [now["id"]]}))
    for t in _tag_ids(c, [t for t in before if t not in want and t in have]):
        _bulk(call(c, "DELETE", f"/tags/{t}/assets", json={"ids": [now["id"]]}))


def _changes(exif, b):
    """The fields that differ from what Immich has."""
    out = {}
    if (exif.get("description") or "") != b["description"]:
        out["description"] = b["description"]
    if b["taken"]:
        try:
            same = abs((datetime.fromisoformat(exif["dateTimeOriginal"]) - datetime.fromisoformat(b["taken"])).total_seconds()) < 1
        except (KeyError, TypeError, ValueError):
            same = False
        if not same:
            out["dateTimeOriginal"] = b["taken"]
    if b["lat"] is not None:
        at = (exif.get("latitude"), exif.get("longitude"))
        if None in at or abs(at[0] - b["lat"]) > 1e-4 or abs(at[1] - b["lon"]) > 1e-4:
            out.update(latitude=b["lat"], longitude=b["lon"])
    return out


def _post_asset(c, path, b):
    when = b["taken"] or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    when = datetime.fromisoformat(when).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    # Do not send the "filename" field: Immich also uses it to determine the sidecar's type and then rejects it.
    data = {"fileCreatedAt": when, "fileModifiedAt": when}
    side = path.with_name(path.name + ".xmp")

    def post(extra, allow=()):
        with open(path, "rb") as f, open(side, "rb") as x:
            return call(c, "POST", "/assets", allow=allow, data={**data, **extra},
                        files={"assetData": (path.name, f, "image/jpeg"), "sidecarData": (side.name, x, "application/xml")})

    r = post({}, allow=(400,))
    if r.status_code == 400:  # older versions require these fields
        r = post({"deviceAssetId": path.name, "deviceId": "fotoscan"})
    r = r.json()
    if r["status"] == "duplicate" and call(c, "GET", f"/assets/{r['id']}").json().get("isTrashed"):
        raise ImmichError(tr("The image is in Immich’s trash. Restore it there, and try again."))
    return r["id"], r["status"]


def sync(photo_id):
    """Bring one photo in Immich in line with the local version. Can be repeated after an error."""
    p = db.one("SELECT * FROM photos WHERE id=? AND deleted=0", photo_id)
    if not p:
        return
    path, b = meta.export(p)
    rkey, s = imaging.render_key(p), dict(p["immich_state"])
    aid = None if p["immich_missing"] else p["immich_id"]
    if not aid:
        s = {}

    def save(**kw):
        s.update(kw)
        db.update("photos", photo_id, immich_id=aid, immich_state=s, immich_missing=0)

    with client() as c:
        # Immich's API cannot clear place or date, so that takes a new file.
        cleared = (s.get("gps") and b["lat"] is None) or (s.get("dated") and not b["taken"])
        fresh = False
        if not aid or s.get("render") != rkey or cleared:
            old = aid
            aid, status = _post_asset(c, path, b)
            fresh = status != "duplicate"
            save(render=rkey, meta="", tags=b["tags"] if fresh else s.get("tags", []), album=s.get("album", "") if old else "",
                 gps=b["lat"] is not None, dated=bool(b["taken"]), old=old if old and old != aid else s.get("old"), faces=[] if fresh else s.get("faces", []))
        if s.get("old"):
            # Move album, favourite and shared links before the old version goes to the trash.
            r = call(c, "PUT", "/assets/copy", allow=(404,), json=dict(sourceId=s["old"], targetId=aid, albums=True, favorite=True,
                                                                      sharedLinks=True, stack=True, sidecar=False))
            if r.status_code == 404:
                save(album="")
            call(c, "DELETE", "/assets", json={"ids": [s["old"]], "force": False})
            save(old=None)
        if not fresh:
            now = call(c, "GET", f"/assets/{aid}").json()
            body = _changes(now.get("exifInfo") or {}, b)
            if body:  # only what changed: every update makes Immich re-read all metadata
                r = call(c, "PATCH", f"/assets/{aid}", allow=(404, 405), json=body)
                if r.status_code in (404, 405):
                    call(c, "PUT", f"/assets/{aid}", json=body)
            _tags(c, now, b["tags"], s.get("tags", []))
            save(tags=b["tags"], gps=b["lat"] is not None, dated=bool(b["taken"]))
        if s.get("album", "") != b["album"]:
            albums = {a["albumName"]: a["id"] for a in call(c, "GET", "/albums").json()}
            if s.get("album") in albums:
                _bulk(call(c, "DELETE", f"/albums/{albums[s['album']]}/assets", json={"ids": [aid]}))
            if b["album"]:
                if b["album"] not in albums:
                    albums[b["album"]] = call(c, "POST", "/albums", json={"albumName": b["album"]}).json()["id"]
                _bulk(call(c, "PUT", f"/albums/{albums[b['album']]}/assets", json={"ids": [aid]}))
            save(album=b["album"])
        if b.get("faces") or s.get("faces"):
            # Immich looks for faces itself in the background. Look again once it has finished.
            save(faces=people.push(c, aid, b.get("faces", []), people.photo_size(p), s.get("faces", [])))
        save(recheck=[time.time() + 45, 3])
        save(meta=meta.meta_key(b))


def recheck(photo_id):
    """Check once Immich has finished in the background: are all tags still there, and are there duplicate faces?"""
    p = db.one("SELECT * FROM photos WHERE id=? AND deleted=0", photo_id)
    if not p or not p["immich_state"].get("recheck"):
        return
    s, b = dict(p["immich_state"]), meta.bundle(p)
    left = s.pop("recheck")[1] - 1
    if p["immich_id"] and not p["immich_missing"] and s.get("meta") == meta.meta_key(b):
        try:
            with client() as c:
                _tags(c, call(c, "GET", f"/assets/{p['immich_id']}").json(), b["tags"], s.get("tags", []))
                s["faces"] = people.push(c, p["immich_id"], b.get("faces", []), people.photo_size(p), s.get("faces", []))
        except ImmichError:
            pass
        if left > 0:
            s["recheck"] = [time.time() + 600, left]
    db.update("photos", photo_id, immich_state=s)


def check():
    """Find images that have been deleted or lack tags in Immich since upload."""
    ps = db.rows("SELECT * FROM photos WHERE immich_id IS NOT NULL AND deleted=0")
    missing = untagged = 0
    with client() as c:
        call(c, "GET", "/albums")
        for p in ps:
            r = call(c, "GET", f"/assets/{p['immich_id']}", allow=(400, 404))
            gone = not r.is_success or bool(r.json().get("isTrashed"))
            missing += gone
            new = dict(immich_missing=int(gone))
            if not gone and not p["upload_state"] and "tags" in r.json() and set(p["immich_state"].get("tags", [])) - {t["value"] for t in r.json()["tags"]}:
                untagged += 1
                new["immich_state"] = {**p["immich_state"], "meta": ""}  # shown as changed and can be uploaded again
            db.update("photos", p["id"], **new)
    return dict(checked=len(ps), missing=missing, untagged=untagged)
