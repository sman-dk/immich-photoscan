"""Lille efterligning af Immichs API. Sætter kun det, Fotoscan bruger."""
import hashlib
import html
import re
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response


def make(old=False):
    app = FastAPI()
    db = app.state.db = dict(assets={}, albums={}, tags={}, people={}, faces={}, fail=None, log=[], deny=None)

    @app.middleware("http")
    async def auth(req: Request, nxt):
        db["log"].append((req.method, req.url.path))
        if req.headers.get("x-api-key") != "k" and not req.url.path.endswith("version"):
            return JSONResponse({"message": "Invalid API key"}, 401)
        if db["deny"] and req.url.path.startswith(db["deny"]):
            return JSONResponse({"message": "Missing required permission: person.read"}, 403)
        if db["fail"] and db["fail"] in req.url.path:
            return JSONResponse({"message": "test-fejl"}, 500)
        return await nxt(req)

    @app.get("/api/server/version")
    def version():
        return dict(major=2 if old else 4, minor=0, patch=1)

    @app.post("/api/assets")
    async def upload(req: Request):
        f = await req.form()
        if old and "deviceAssetId" not in f:
            return JSONResponse({"message": ["deviceAssetId should not be empty"]}, 400)
        for field, ext in (("assetData", ".jpg"), ("sidecarData", ".xmp")):  # som canUploadFile i Immich
            name = f.get("filename") or f[field].filename
            if not name.endswith(ext):
                return JSONResponse({"message": f"Unsupported file type {name}"}, 400)
        data = await f["assetData"].read()
        sha = hashlib.sha1(data).hexdigest()
        for a in db["assets"].values():
            if a["sha"] == sha:
                return JSONResponse(dict(id=a["id"], status="duplicate"), 200)
        i = str(uuid.uuid4())
        db["assets"][i] = dict(id=i, sha=sha, data=data, xmp=(await f["sidecarData"].read()).decode(), isTrashed=False, name=f["assetData"].filename,
                               created=f["fileCreatedAt"], upd={}, tags=set())
        block = re.search(r"<digiKam:TagsList>(.*?)</digiKam:TagsList>", db["assets"][i]["xmp"], re.S)
        db["assets"][i]["tags"] = {html.unescape(t) for t in re.findall(r"<rdf:li>(.*?)</rdf:li>", block[1])} if block else set()
        return JSONResponse(dict(id=i, status="created"), 201)

    @app.put("/api/assets/copy")
    def copy(b: dict):
        if old:
            return JSONResponse({"message": "Cannot PUT"}, 404)
        for a in db["albums"].values():
            if b["sourceId"] in a["assets"]:
                a["assets"].add(b["targetId"])

    def _update(i, b):
        db["assets"][i]["upd"].update(b)
        return {}

    @app.api_route("/api/assets/{i}", methods=["PUT", "PATCH"])
    async def upd(i: str, req: Request):
        if req.method != ("PUT" if old else "PATCH"):
            return JSONResponse({"message": "Cannot"}, 404)
        return _update(i, await req.json())

    @app.get("/api/assets/{i}")
    def get(i: str):
        a = db["assets"].get(i)
        return dict(id=i, isTrashed=a["isTrashed"], tags=[dict(id="t", value=t) for t in a["tags"]], exifInfo=dict(a["upd"])) if a else JSONResponse({"message": "Not found or no asset.read access"}, 400)

    @app.delete("/api/assets", status_code=204)
    def delete(b: dict):
        assert b["force"] is False
        for i in b["ids"]:
            db["assets"][i]["isTrashed"] = True

    @app.get("/api/albums")
    def albums():
        return [dict(id=k, albumName=a["name"]) for k, a in db["albums"].items()]

    @app.post("/api/albums", status_code=201)
    def album(b: dict):
        i = str(uuid.uuid4())
        db["albums"][i] = dict(name=b["albumName"], assets=set())
        return dict(id=i)

    @app.api_route("/api/albums/{i}/assets", methods=["PUT", "DELETE"])
    async def album_assets(i: str, req: Request):
        ids, s = (await req.json())["ids"], db["albums"][i]["assets"]
        out = [dict(id=x, success=(x not in s) == (req.method == "PUT"), error="duplicate" if req.method == "PUT" else "not_found") for x in ids]
        s.update(ids) if req.method == "PUT" else s.difference_update(ids)
        return out

    @app.put("/api/tags")
    def tags(b: dict):
        return [dict(id=db["tags"].setdefault(t, str(uuid.uuid4())), value=t) for t in b["tags"]]

    @app.api_route("/api/tags/{i}/assets", methods=["PUT", "DELETE"])
    async def tag_assets(i: str, req: Request):
        name = next(k for k, v in db["tags"].items() if v == i)
        for x in (await req.json())["ids"]:
            t = db["assets"][x]["tags"]
            t.add(name) if req.method == "PUT" else t.discard(name)
        return [dict(id=x, success=True) for x in (await req.json())["ids"]]

    def person(i):
        p = db["people"][i]
        return dict(id=i, name=p["name"], birthDate=p.get("birth"), isHidden=False, thumbnailPath="x", updatedAt="1")

    @app.get("/api/people")
    def people(page: int = 1, size: int = 500, withHidden: bool = False):
        ids = [i for i in db["people"] if any(f["person"] == i for f in db["faces"].values()) or db["people"][i].get("seen")]  # som Immich: kun med ansigter
        return dict(people=[person(i) for i in ids[(page - 1) * 2:page * 2]], hasNextPage=len(ids) > page * 2, total=len(ids), hidden=0)

    @app.get("/api/people/{i}")
    def one(i: str):
        return person(i) if i in db["people"] else JSONResponse({"message": "Not found"}, 400)

    @app.post("/api/people", status_code=201)
    def create(b: dict):
        i = str(uuid.uuid4())
        db["people"][i] = dict(name=b["name"])
        return person(i)

    @app.get("/api/people/{i}/thumbnail")
    def thumb(i: str):
        import cv2
        import numpy as np
        return Response(cv2.imencode(".jpg", np.full((80, 80, 3), (90, 140, 190), np.uint8))[1].tobytes(), media_type="image/jpeg")

    @app.get("/api/faces")
    def faces(id: str):
        return [dict(id=k, boundingBoxX1=f["box"][0], boundingBoxY1=f["box"][1], boundingBoxX2=f["box"][2], boundingBoxY2=f["box"][3], imageWidth=f["size"][0], imageHeight=f["size"][1],
                     person=person(f["person"]) if f["person"] else None, sourceType=f["src"]) for k, f in db["faces"].items() if f["asset"] == id]

    @app.post("/api/faces", status_code=201)
    def face(b: dict):
        assert all(isinstance(b[k], int) for k in ("x", "y", "width", "height", "imageWidth", "imageHeight")) and b["personId"] in db["people"]
        db["faces"][str(uuid.uuid4())] = dict(asset=b["assetId"], person=b["personId"], src="manual", size=(b["imageWidth"], b["imageHeight"]),
                                              box=(b["x"], b["y"], b["x"] + b["width"], b["y"] + b["height"]))

    @app.put("/api/faces/{i}")
    def reassign(i: str, b: dict):
        assert i in db["people"]
        db["faces"][b["id"]]["person"] = i
        return person(i)

    @app.delete("/api/faces/{i}", status_code=204)
    def unface(i: str, b: dict):
        assert isinstance(b["force"], bool)
        del db["faces"][i]

    return app
