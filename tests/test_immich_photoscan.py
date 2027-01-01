import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.update(PHOTOSCAN_ENV="/missing", PHOTOSCAN_DATA=tempfile.mkdtemp(), PHOTOSCAN_DEMO="1", PHOTOSCAN_PASSWORD="hemmelig", PHOTOSCAN_TIMEZONE="Europe/Copenhagen",
                  IMMICH_URL="http://127.0.0.1:18291", IMMICH_API_KEY="k")

import cv2
import httpx
import numpy as np
import pytest
import uvicorn
from fastapi.testclient import TestClient

from immich_photoscan import config, db, i18n, imaging, meta, people, scanner
from immich_photoscan.app import app
from tests.fake_immich import make


def wait(f, t=40):
    end = time.time() + t
    while time.time() < end:
        if r := f():
            return r
        time.sleep(0.1)
    raise AssertionError("Tiden løb ud")


@pytest.fixture(scope="session")
def c():
    with TestClient(app) as c:
        assert c.get("/api/photos").status_code == 401
        assert c.post("/api/login", json={"password": "nej"}).status_code == 401
        assert c.post("/api/login", json={"password": "hemmelig"}).status_code == 200
        # Most tests use Danish, which every installation had before v18. test_languages covers the others.
        assert c.put("/api/settings", json={"lang": "da"}).status_code == 200
        yield c


@pytest.fixture(params=[False, True], ids=["v4", "v2"])
def immich(request):
    a = make(request.param)
    s = uvicorn.Server(uvicorn.Config(a, port=18291, log_level="error"))
    db.execute("UPDATE people SET immich_id=NULL, lost=0, confirm=1") if (config.DATA / "fotoscan.db").exists() else None
    people.state.update(at=0.0, error=None)
    t = threading.Thread(target=s.run)
    t.start()
    wait(lambda: s.started)
    yield a.state.db
    s.should_exit = True
    t.join()


def scan(c, **kw):
    r = c.post("/api/scans", json={"device": "demo:0", "dpi": 150, **kw})
    assert r.status_code == 200, r.text
    i = r.json()["id"]
    return wait(lambda: (s := c.get(f"/api/scans/{i}").json())["status"] in ("done", "failed") and s)


def ready(c, s, on=True):
    r = c.post(f"/api/scans/{s['id']}/ready", json={"ready": on})
    assert r.status_code == 200, r.text


def patch(c, i, **kw):
    r = c.patch(f"/api/photos/{i}", json=kw)
    assert r.status_code == 200, r.text
    return r.json()


def new_person(c, name):
    return c.post("/api/people", json={"name": name}).json()["id"]


def upload(c, *ids):
    c.post("/api/immich/upload", json={"ids": ids})
    wait(lambda: not db.one("SELECT id FROM photos WHERE upload_state IS NOT NULL"))
    return {p["id"]: p for p in c.get("/api/photos").json()}


def corners(b):
    a = math.radians(b["angle"])
    return np.array([[b["cx"] + sx * b["w"] / 2 * math.cos(a) - sy * b["h"] / 2 * math.sin(a), b["cy"] + sx * b["w"] / 2 * math.sin(a) + sy * b["h"] / 2 * math.cos(a)]
                     for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))])


@pytest.mark.parametrize("bg", [(238, 238, 236), (20, 20, 22)], ids=["hvidt låg", "sort karton"])
def test_detect_finds_position_and_angle(bg):
    from skimage import data
    page = np.full((3508, 2480, 3), bg, np.uint8)
    page = np.clip(page + np.random.default_rng(1).normal(0, 2, page.shape), 0, 255).astype(np.uint8)
    truth = [dict(cx=620, cy=650, w=1000, h=800, angle=4.0), dict(cx=1800, cy=700, w=800, h=1000, angle=-7.0), dict(cx=1240, cy=2500, w=1700, h=1200, angle=1.5)]
    for t, im in zip(truth, (data.coffee(), data.astronaut(), data.chelsea())):
        im = cv2.resize(cv2.cvtColor(im, cv2.COLOR_RGB2BGR), (t["w"], t["h"]))
        M = cv2.getAffineTransform(np.float32([[0, 0], [t["w"], 0], [t["w"], t["h"]]]), np.float32(corners(t)[:3]))
        w, m = cv2.warpAffine(im, M, (2480, 3508)), cv2.warpAffine(np.full(im.shape[:2], 255, np.uint8), M, (2480, 3508))
        page[m > 127] = w[m > 127]
    got = imaging.detect(page)
    assert len(got) == 3
    for t, g in zip(truth, got):
        assert np.abs(corners(t) - corners(g)).max() < 14, (t, g)  # ca. 1 mm ved 300 DPI
        assert abs(t["angle"] - g["angle"]) < 0.4


def test_touching_photos_are_split():
    page = np.full((3000, 2400, 3), 240, np.uint8)
    page[200:1200, 200:1200] = (60, 90, 120)
    page[1150:2100, 1180:2200] = (120, 80, 40)
    assert len(imaging.detect(page)) == 2


def test_extract_matches_box():
    img = np.zeros((1000, 1000, 3), np.uint8)
    b = dict(cx=500, cy=450, w=400, h=200, angle=20.0)
    cv2.fillConvexPoly(img, corners(b).round().astype(np.int32), (0, 0, 255))
    cv2.circle(img, tuple(corners(b)[0].round().astype(int).tolist()), 25, (0, 255, 0), -1)
    out = imaging.extract(img, b)
    assert out.shape == (200, 400, 3) and out[100, 200].tolist() == [0, 0, 255] and out[4, 4].tolist() == [0, 255, 0]
    assert imaging.extract(img, b, 1)[4, -5].tolist() == [0, 255, 0]  # 90° med uret: øverst til højre


@pytest.mark.parametrize("q", range(4))
def test_orientation_from_faces(q):
    from skimage import data
    im = cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR)
    assert imaging.guess_quarter(np.ascontiguousarray(np.rot90(im, q))) == q


def print_on_lid(border, angle, lid=(6, 6, 6), sky=False, pic_angle=0.0):
    """Foto med lys kant (V, H, Ø, N) på låget. Returnerer side, papirboks og motivboks."""
    from skimage import data
    im = cv2.resize(cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR), (1000, 700))
    if sky:  # overbelyst himmel, der går i ét med kanten til venstre
        edge = 230 + cv2.GaussianBlur(np.random.default_rng(6).normal(0, 1, (700, 1)), (0, 0), 8)[:, 0] * 500
        for y, e in enumerate(edge.clip(60, 500).astype(int)):
            im[y, :e] = 243
    l, r, t, b = border
    paper = np.full((700 + t + b, 1000 + l + r, 3), 244, np.uint8)
    paper[t:t + 700, l:l + 1000] = im
    h, w = paper.shape[:2]
    out = dict(cx=850.0, cy=1200.0, w=float(w), h=float(h), angle=angle)
    M = cv2.getAffineTransform(np.float32([[0, 0], [w, 0], [w, h]]), np.float32(corners(out)[:3]))
    page = lid_page(lid)
    size = page.shape[1::-1]
    m = cv2.warpAffine(np.full((h, w), 255, np.uint8), M, size) / 255.0
    page = (page * (1 - m[..., None]) + cv2.warpAffine(paper, M, size) * m[..., None]).astype(np.uint8)
    a = math.radians(angle)
    dx, dy = (l - r) / 2, (t - b) / 2
    pic = dict(cx=850 + dx * math.cos(a) - dy * math.sin(a), cy=1200 + dx * math.sin(a) + dy * math.cos(a), w=1000.0, h=700.0, angle=angle)
    return page, out, pic


@pytest.mark.parametrize("lid", [(6, 6, 6), (225, 225, 223)], ids=["sort", "lyst"])
@pytest.mark.parametrize("border,sky", [((40, 40, 40, 40), False), ((40, 40, 40, 40), True), ((36, 44, 30, 48), False), ((40, 40, 40, 170), False), ((3, 0, 3, 0), False), ((4, 4, 4, 4), False)],
                         ids=["ens", "himmel", "skæv", "polaroid", "tynd-to-sider", "tynd"])
def test_trim(lid, border, sky):
    page, paper, pic = print_on_lid(border, 1.3, lid, sky)
    if lid[0] > 60 and max(border) < 5:
        pytest.skip("Tynd lys streg mod lyst låg kan ikke skelnes")
    found = imaging.detect(page)
    assert len(found) == 1
    t = imaging.trim(page, found[0])
    assert t and np.abs(corners(t) - corners(pic)).max() < 14, (t, pic)
    again = imaging.trim(page, t)  # et tryk mere må ikke æde af motivet
    assert not again or again["w"] > 0.97 * t["w"] and again["h"] > 0.97 * t["h"]


def test_trim_keeps_photo_without_border():
    page, _, pic = print_on_lid((0, 0, 0, 0), -2.0)
    b = imaging.detect(page)[0]
    t = imaging.trim(page, b) or b
    assert t["w"] > 980 and t["h"] > 680


@pytest.mark.parametrize("off", [-4, -1.5, 0.8, 3])
def test_straighten(off):
    page, paper, pic = print_on_lid((40, 40, 40, 40), 1.3)
    r = imaging.straighten(page, {**paper, "angle": paper["angle"] + off})
    assert r and abs(r["angle"] - 1.3) < 0.15 and np.abs(corners(r) - corners(paper)).max() < 8
    # Efter beskæring: kun vinklen rettes
    q = imaging.straighten(page, {**pic, "w": 990.0, "h": 690.0, "angle": 1.3 + off / 2})
    assert q and abs(q["angle"] - 1.3) < 0.2 and q["w"] == 990


def P(**kw):
    return {**dict(faces=[], date_prec=None, y=None, m=None, d=None, circa=0, date_base=None, seq=0, description=""), **kw}


def test_dates(c):
    p = P(**meta.check_date(dict(prec="month", y=1984, m=6)))
    assert meta.date_text(p) == "Juni 1984" and meta.taken(p).isoformat() == "1984-06-01T12:00:00+02:00"
    p = P(**meta.check_date(dict(prec="year", y=1952, circa=True)), seq=3, description="Ferie")
    assert meta.description(p) == "Ca. 1952. Ferie" and meta.taken(p).isoformat() == "1952-01-01T12:03:00+01:00"
    assert meta.taken(P(**meta.check_date(dict(prec="year", y=1885)))).isoformat() == "1885-01-01T12:00:00+01:00"
    for bad in (dict(prec="day", y=1983, m=2, d=29), dict(prec="year", y=2999), dict(prec="month", y=1984)):
        with pytest.raises(ValueError):
            meta.check_date(bad)


def test_parse_scanimage():
    o = scanner.describe(scanner.parse_options("""
    --mode Lineart|Gray|Color [Color]
    --resolution 75|150|300|600|1200dpi [75]
    --source Flatbed|Transparency Unit [Flatbed]
    --lamp-off[=(yes|no)] [no]
    -l 0..216.07mm [0]
    -x 0..216.07mm [216.07]
    -y 0..297.18mm (in steps of 0.0211639) [297.18]"""))
    assert (o["dpi"], o["mode"], o["source"], o["x"], o["y"]) == (600, "Color", "Flatbed", 216.07, 297.18)


HAS_TEST = shutil.which("scanimage") and "test:0" in subprocess.run(["scanimage", "-f", "%d%n"], capture_output=True, text=True).stdout


@pytest.mark.skipif(not HAS_TEST, reason="SANE's testbackend er ikke slået til")
def test_real_scanimage(c, tmp_path):
    ds = wait(lambda: c.get("/api/scanners").json())
    assert ds[0]["id"] == "test:0"
    assert c.get("/api/scanners/options", params={"device": "test:0"}).json()["mode"] == "Color"
    s = scan(c, device="test:0", source="Flatbed")
    assert s["status"] == "done" and s["photos"] and s["width"] > 1000
    n = len(c.get("/api/scans").json())
    scan(c, device="test:0", source="Automatic Document Feeder")
    wait(lambda: c.get("/api/status").json()["processing"] == 0)
    assert len(c.get("/api/scans").json()) == n + 10
    # Afbryd en langsom scanning
    c.post("/api/scans", json={"device": "test:0", "dpi": 1200, "source": "Flatbed"})
    time.sleep(0.3)
    c.post("/api/scans/cancel")
    wait(lambda: not c.get("/api/status").json()["job"]["active"])
    assert scanner.DEVICE.acquire(timeout=1) is True
    scanner.DEVICE.release()


def test_bad_input(c):
    assert c.post("/api/scans", json={"device": "--help", "dpi": 150}).status_code == 400
    assert c.get("/api/photos/9999/image").status_code == 404
    s = scan(c)
    i = s["photos"][0]["id"]
    assert c.patch(f"/api/photos/{i}", json={"approved": True}).status_code == 400
    assert c.patch(f"/api/photos/{i}", json={"box": dict(cx=-5, cy=0, w=50, h=50, angle=0)}).status_code == 400
    assert c.post(f"/api/scans/{s['id']}/redetect").status_code == 200
    assert c.delete(f"/api/scans/{s['id']}").status_code == 200


def test_edit_and_duplicates(c, monkeypatch):
    real = scanner._demo
    monkeypatch.setattr(scanner, "_demo", lambda dpi, path, prog, cancel, seed, n: real(dpi, path, prog, cancel, 3, n))  # fast motiv
    place = c.post("/api/places", json=dict(label="Bagsværd Sø", lat=55.77, lon=12.46)).json()["id"]
    st = c.post("/api/stacks", json=dict(name="Album 1", place_id=place, album="Far", date=dict(prec="year", y=1961))).json()["id"]
    s = scan(c, stack_id=st)
    ps = s["photos"]
    assert len(ps) == 3 and [p["taken"][11:16] for p in ps] == ["12:00", "12:01", "12:02"]
    assert {p["place"] for p in ps} == {"Bagsværd Sø"} and {p["album"] for p in ps} == {"Far"}
    c.post(f"/api/photos/{ps[0]['id']}/split", json={"axis": "x"})
    now = c.get(f"/api/scans/{s['id']}").json()["photos"]
    assert len(now) == 4
    c.post("/api/photos/merge", json={"ids": [now[0]["id"], now[3]["id"]]})
    back = c.get(f"/api/scans/{s['id']}").json()["photos"]
    assert len(back) == 3 and np.abs(corners(back[0]["box"]) - corners(ps[0]["box"])).max() < 1
    assert not [p for p in c.get("/api/photos").json() if p["scan_id"] == s["id"]]
    j = c.post(f"/api/scans/{s['id']}/photos", json={**ps[1]["box"], "cx": ps[1]["box"]["cx"] + 3}).json()["id"]
    ready(c, s)
    patch(c, j, quarter=1)  # vendt duplikat, og drejning er tilladt efter klargøring
    for bad in (c.patch(f"/api/photos/{j}", json={"box": ps[1]["box"]}), c.patch(f"/api/photos/{j}", json={"adj": {"auto": 5}}), c.post(f"/api/photos/{j}/trim"),
                c.post(f"/api/photos/{j}/split", json={"axis": "x"}), c.post(f"/api/scans/{s['id']}/redetect")):
        assert bad.status_code == 400 and "klargøring" in bad.json()["detail"]
    d = {p["id"]: p["dups"] for p in c.get("/api/photos").json()}
    assert ps[1]["id"] in d[j] and j in d[ps[1]["id"]]
    c.post(f"/api/photos/{j}/not-duplicate", json={"ids": d[j]})
    assert not {p["id"]: p["dups"] for p in c.get("/api/photos").json()}[j]


def test_upload_flow(c, immich):
    s = scan(c)
    a, b, x = (p["id"] for p in s["photos"])
    assert c.post("/api/immich/upload", json={"ids": [a]}).json()["queued"] == 0  # ikke klargjort
    ready(c, s)
    pl = c.post("/api/places", json=dict(label=f"Mormors hus {time.time()}", lat=56.123456, lon=-9.5)).json()["id"]
    label = db.one("SELECT label FROM places WHERE id=?", pl)["label"]
    patch(c, a, date=dict(prec="month", y=1984, m=6), description="Æbler & <børn>\n\"sommer\"", place_id=pl, faces=[dict(person=new_person(c, "Åse"))], tags=["Ferie/Strand"], album="Familien", approved=True)
    patch(c, b, date=dict(prec="year", y=1969), approved=True)
    patch(c, x, date=dict(prec="unknown"), approved=True)
    got = upload(c, a, b, x)
    assert [got[i]["status"] for i in (a, b, x)] == ["uploaded"] * 3, got[a]["error"]
    assert len(immich["assets"]) == 3
    p = db.one("SELECT * FROM photos WHERE id=?", a)
    A = immich["assets"][p["immich_id"]]
    assert A["created"].startswith("1984-06-01T1") and [v["name"] for v in immich["albums"].values()] == ["Familien"]

    def tags_of(data, suffix):
        f = config.TMP / f"t{suffix}"
        f.write_bytes(data)
        return json.loads(subprocess.run(["exiftool", "-j", "-n", "-G1", "-charset", "UTF8", str(f)], capture_output=True, text=True).stdout)[0]

    e, m = tags_of(A["data"], ".jpg"), tags_of(A["xmp"].encode(), ".xmp")
    desc = "Juni 1984. Æbler & <børn>\n\"sommer\""
    assert e["IFD0:ImageDescription"].replace("..", "\n") and e["ExifIFD:DateTimeOriginal"].startswith("1984:06:01 12:")
    assert m["XMP-dc:Description"] == m["XMP-tiff:ImageDescription"] == desc
    assert m["XMP-exif:DateTimeOriginal"].endswith("+02:00") and "Composite:SubSecDateTimeOriginal" not in e
    assert m["XMP-digiKam:TagsList"] == ["Personer/Åse", f"Steder/{label}", "Ferie/Strand"]
    assert abs(m["XMP-exif:GPSLatitude"] - 56.123456) < 1e-5 and abs(m["XMP-exif:GPSLongitude"] + 9.5) < 1e-5
    assert abs(e["Composite:GPSLongitude"] + 9.5) < 1e-5
    f = config.EXPORT / p["export_path"]
    assert f.exists() and f.with_name(f.name + ".xmp").exists() and f.parent.name == "1984"

    # Kun metadata ændret: samme billede i Immich
    assert patch(c, a, date=dict(prec="month", y=1985, m=7), faces=[dict(person=new_person(c, "Bo"))], album="Ferier")["status"] == "changed"
    assert upload(c, a)[a]["status"] == "uploaded" and len(immich["assets"]) == 3
    assert A["upd"]["dateTimeOriginal"].startswith("1985-07-01T12:") and "Personer/Bo" in A["tags"] and "Personer/Åse" not in A["tags"]
    where = {v["name"]: v["assets"] for v in immich["albums"].values()}
    assert A["id"] in where["Ferier"] and A["id"] not in where["Familien"]

    # Ændret billede: ny fil, den gamle i papirkurven, også når første forsøg fejler midtvejs
    ready(c, s, False)
    patch(c, a, adj=dict(brightness=30))
    ready(c, s)
    immich["fail"] = "/assets/copy"
    assert upload(c, a)[a]["status"] == "failed" and not A["isTrashed"]
    immich["fail"] = None
    assert upload(c, a)[a]["status"] == "uploaded" and A["isTrashed"] and len(immich["assets"]) == 4
    new = db.one("SELECT immich_id FROM photos WHERE id=?", a)["immich_id"]
    assert new in where["Ferier"] and new != A["id"]

    # Fjernet sted kan ikke ryddes via API'et og kræver ny fil
    patch(c, a, place_id=None)
    assert upload(c, a)[a]["status"] == "uploaded" and len(immich["assets"]) == 5

    # Slettet i Immich
    immich["assets"].pop(db.one("SELECT immich_id FROM photos WHERE id=?", b)["immich_id"])
    assert c.post("/api/immich/check").json()["missing"] >= 1
    assert {p["id"]: p for p in c.get("/api/photos").json()}[b]["status"] == "missing"
    assert upload(c, b)[b]["status"] == "uploaded"
    db.execute("UPDATE photos SET immich_id=NULL, deleted=1")


def test_approved_photos_are_archived(c):
    s = scan(c)
    i = s["photos"][0]["id"]
    ready(c, s)
    patch(c, i, date=dict(prec="day", y=1977, m=8, d=9), approved=True)
    p = wait(lambda: (q := db.one("SELECT * FROM photos WHERE id=?", i))["export_path"] and q)
    assert p["export_path"].startswith("1977/1977-08-09_")
    assert list(config.BACKUP.glob("*.db"))
    raw = imaging.read(imaging.raw_path(s["id"]))
    assert raw.shape[1] == s["width"]


def lid_page(bg, noise=1.0):
    page = np.random.default_rng(3).normal(0, noise, (2400, 1700, 3)) + np.array(bg)
    if bg[0] < 60:  # scannerens grå metalkanter langs siderne
        page[:, :30], page[:, -60:] = 165, 120
    return np.clip(page, 0, 255).astype(np.uint8)


def lake():
    """Himmel, sort skovbånd og vand: båndet har næsten samme farve som et sort låg."""
    from skimage import data
    im = cv2.resize(cv2.cvtColor(data.coffee(), cv2.COLOR_RGB2BGR), (1100, 750))
    im[:, :380] = np.linspace(110, 170, 750)[:, None, None]
    leaves = cv2.GaussianBlur(np.random.default_rng(4).normal(0, 1, (750, 130)), (0, 0), 3)
    im[:, 380:510] = np.clip(6 + leaves * 60, 3, 60)[..., None]
    return im


@pytest.mark.parametrize("bg", [(6, 6, 6), (238, 238, 236)], ids=["sort", "hvidt"])
def test_dark_band_does_not_split_photo(bg):
    page = lid_page(bg)
    page[1300:2050, 300:1400] = lake()
    got = imaging.detect(page)
    assert len(got) == 1 and abs(got[0]["w"] - 1100) < 20 and abs(got[0]["h"] - 750) < 20


@pytest.mark.parametrize("bg", [(6, 6, 6), (238, 238, 236)], ids=["sort", "hvidt"])
@pytest.mark.parametrize("gap", [50, 80])
def test_neighbours_of_same_size_stay_apart(bg, gap):
    _neighbours(bg, gap)


@pytest.mark.parametrize("gap", [16, 24, 30])
def test_close_neighbours_on_black_lid(gap):
    _neighbours((6, 6, 6), gap)


def _neighbours(bg, gap):
    from skimage import data
    page = lid_page(bg).astype(np.float32)
    ims = [cv2.resize(cv2.cvtColor(f(), cv2.COLOR_RGB2BGR), (600, 800)) for f in (data.coffee, data.astronaut)]
    xs = (200, 800 + gap)
    if bg[0] > 60:  # blød skygge omkring fotos på hvidt låg
        m = np.zeros(page.shape[:2], np.float32)
        for x in xs:
            m[500:1300, x:x + 600] = 1
        page *= (1 - 0.3 * cv2.GaussianBlur(m, (0, 0), 8))[..., None]
    for x, im in zip(xs, ims):
        page[500:1300, x:x + 600] = im
    assert len(imaging.detect(page.clip(0, 255).astype(np.uint8))) == 2


@pytest.mark.parametrize("level", [0, 0.3, 0.6])
def test_ragged_dark_band_on_black_lid(level):
    """Uregelmæssig skovkant ind mod et bånd, der går helt eller næsten i ét med låget."""
    rng = np.random.default_rng(5)
    im = lake()
    edge = lambda x: (x + cv2.GaussianBlur(rng.normal(0, 1, (750, 1)), (0, 0), 6)[:, 0] * 160).astype(int)
    for y, (a, b) in enumerate(zip(edge(380), edge(520))):
        im[y, a:b] = 6 + rng.integers(0, 25, (b - a, 1)) * level
    page = lid_page((6, 6, 6))
    page[1300:2050, 300:1400] = im
    got = imaging.detect(page)
    assert len(got) == 1 and abs(got[0]["w"] - 1100) < 20


def test_old_database_is_upgraded(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    with db.conn() as c:
        c.executescript(db.SCHEMA)
        for i in (1, 2):
            c.execute("INSERT INTO scans(id, created, status) VALUES(?, '', 'done')", (i,))
            c.execute("INSERT INTO photos(scan_id, created, updated, box, approved) VALUES(?, '', '', '{}', ?)", (i, i - 1))
    db.init()
    db.init()
    assert [s["ready"] for s in db.rows("SELECT ready FROM scans ORDER BY id")] == [0, 1]


def test_render_key_is_stable():
    """Ændres nøglen, bliver alle uploadede fotos markeret som ændrede."""
    p = dict(box=dict(cx=1.0, cy=2.0, w=30.0, h=40.0, angle=0.5), quarter=1, adj=dict(auto=5, brightness=0, contrast=0, saturation=0, warmth=0))
    assert imaging.render_key(p) == "f57864b542068d05"
    assert imaging.render_key({**p, "adj": {**p["adj"], "shadows": 1}}) != "f57864b542068d05"


def test_shadows_lift_only_dark_tones():
    ramp = np.repeat(np.arange(256, dtype=np.uint8)[None, :, None], 3, axis=2)
    for s in (100, 40, -100):
        out = imaging.adjust(ramp, dict(shadows=s))[0, :, 0].astype(int)
        assert (np.diff(out) >= 0).all() and out[0] == 0 and out[255] == 255 and abs(out[200] - 200) < 8
    assert imaging.adjust(ramp, dict(shadows=60))[0, 25, 0] > 45
    # Samme resultat i 8 og 16 bit
    for a in (dict(auto=50, shadows=40, brightness=20, contrast=-30, saturation=25, warmth=10),):
        img = np.random.default_rng(1).integers(20, 220, (60, 60, 3), np.uint8)
        deep = imaging.adjust(img.astype(np.uint16) * 257, a)
        assert np.abs(deep / 257 - imaging.adjust(img, a)).max() < 3


def test_merge_reduces_noise_and_aligns(tmp_path):
    from skimage import data
    clean = cv2.resize(cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR), (1500, 1500)).astype(np.float32) * 0.5 + 4
    rng, files = np.random.default_rng(7), []
    for n, (dx, dy) in enumerate(((0, 0), (0.4, 1.6), (-1, -2.3), (0, 0.5))):
        im = cv2.warpAffine(clean, np.float32([[1, 0, dx], [0, 1, dy]]), (1500, 1500), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        files.append(tmp_path / f"{n}.tif")
        cv2.imwrite(str(files[-1]), (im + rng.normal(0, 4, im.shape)).clip(0, 255).round().astype(np.uint8))
    assert imaging.merge(files, tmp_path / "ud.tif", 300) == 4
    out = imaging.read(tmp_path / "ud.tif", deep=True)
    assert out.dtype == np.uint16
    err = lambda x: float(np.std((x - clean)[20:-20, 20:-20]))
    assert err(out / 257) < 0.62 * err(imaging.read(files[0]).astype(np.float32))
    # Et flyttet foto må ikke blandes ind
    cv2.imwrite(str(files[1]), np.rot90(clean).astype(np.uint8))
    assert imaging.merge(files[:2], tmp_path / "x.tif", 300) == 1


def test_defaults_and_multipass(c):
    assert c.put("/api/settings", json={"adj": {"shadows": 35, "auto": 10}}).status_code == 200
    s = scan(c, passes=4)
    assert s["status"] == "done" and not s["error"] and all(p["adj"]["shadows"] == 35 for p in s["photos"])
    assert imaging.read(imaging.raw_path(s["id"]), deep=True).dtype == np.uint16
    i = s["photos"][0]["id"]
    assert c.get(f"/api/photos/{i}/try.jpg", params={"adj": json.dumps({"shadows": 80})}).headers["content-type"] == "image/jpeg"
    assert c.get(f"/api/photos/{i}/file").status_code == 200  # fuld opløsning fra 16 bit
    c.put("/api/settings", json={"adj": {}})
    assert c.post("/api/settings/apply").json()["count"] >= 3
    assert c.get(f"/api/scans/{s['id']}").json()["photos"][0]["adj"]["shadows"] == 0


def test_hardware_tuning(monkeypatch):
    o = scanner.describe(scanner.parse_options("""
    --mode Lineart|Halftone|Gray|Color [Lineart]
    --resolution 50..600dpi (in steps of 1) [600]
    --brightness -127..127 (in steps of 1) [0]
    --contrast -127..127 (in steps of 1) [0]"""))
    assert o["tune"]["brightness"] == dict(min=-127, max=127, default=0) and o["mode"] == "Color"


@pytest.mark.parametrize("q", range(4))
def test_face_box_follows_crop_and_rotation(q):
    p = dict(box=dict(cx=1000.0, cy=800.0, w=900.0, h=600.0, angle=7.0), quarter=q, faces=[])
    rect = [0.2, 0.3, 0.1, 0.15]
    box = people.to_scan(p, rect)
    assert np.allclose(people.to_photo(p, box), rect, atol=1e-4)
    # Samme punkt i billedet: farv ansigtet i scanningen, og find det i udklippet
    img = np.zeros((1700, 2000, 3), np.uint8)
    cv2.fillConvexPoly(img, corners(box).round().astype(np.int32), (255, 255, 255))
    ys, xs = np.nonzero(imaging.extract(img, p["box"], q)[..., 0] > 128)
    W, H = people.photo_size(p)
    assert np.allclose([xs.min() / W, ys.min() / H, np.ptp(xs) / W, np.ptp(ys) / H], rect, atol=0.006)
    # Drej og beskær bagefter: midten er stadig på det samme sted i scanningen
    n = {**p, "quarter": q + 1, "box": {**p["box"], "w": 800.0, "cx": 990.0}}
    x, y, w, h = people.to_photo(n, box)
    back = people.to_scan(n, [x, y, w, h])
    assert abs(back["cx"] - box["cx"]) < 0.1 and abs(back["cy"] - box["cy"]) < 0.1
    assert people.to_photo({**p, "box": {**p["box"], "cx": 3000.0}}, box) is None


def face_scan(c):
    """En scanning med et rigtigt ansigt: demoscanneren har kun landskaber."""
    from skimage import data
    s = scan(c, dpi=300)
    raw = imaging.read(imaging.raw_path(s["id"]))
    p = s["photos"][2]
    b = p["box"]
    im = cv2.resize(cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR), (900, 900))
    x, y = int(b["cx"] - 450), int(b["cy"] - 450)
    raw[y:y + 900, x:x + 900] = im
    cv2.imwrite(str(imaging.raw_path(s["id"])), raw)
    imaging.make_preview(s["id"], raw)
    ready(c, s)
    return s, p["id"]


def get_photo(c, i):
    return next(p for p in c.get("/api/photos").json() if p["id"] == i)


def test_faces_are_suggested(c):
    s, i = face_scan(c)
    f = get_photo(c, i)["faces"]
    assert len(f) == 1 and f[0]["person"] is None
    # Et slettet forslag kommer ikke igen, og et forslag uden navn uploades ikke
    assert "faces" not in meta.bundle(db.one("SELECT * FROM photos WHERE id=?", i))
    patch(c, i, faces=[])
    from immich_photoscan import worker
    worker.find_faces()
    assert get_photo(c, i)["faces"] == []
    # Efter drejning ledes der igen; med hovedet på siden må der gerne mangle noget
    assert patch(c, i, quarter=1)["quarter"] == 1
    for bad in ([dict(rect=[0.5, 0.5, 0.0, 0.1])], [dict(rect=[1.2, 0, 0.1, 0.1])], [dict(person=99999)]):
        assert c.patch(f"/api/photos/{i}", json={"faces": bad}).status_code == 400
    db.execute("UPDATE photos SET deleted=1")


def test_faces_upload(c, immich):
    immich["people"] |= {"im-anna": dict(name="Anna", birth="1960-05-01", seen=1), "im-hans1": dict(name="Hans", seen=1), "im-hans2": dict(name="Hans", seen=1), "im-x": dict(name="", seen=1)}
    assert c.post("/api/people/sync").json()["count"] == 3
    L = {p["name"]: p for p in c.get("/api/lists").json()["people"] if p["linked"]}
    anna = L["Anna"]
    assert anna["birth"] == "1960-05-01" and c.get(f"/api/people/{anna['id']}/thumb.jpg").status_code == 200
    s, i = face_scan(c)
    f = get_photo(c, i)["faces"][0]
    ny = new_person(c, "Ny, [Person] {x}|y")
    box2 = [0.7, 0.6, 0.12, 0.2]
    p = patch(c, i, date=dict(prec="year", y=1971), approved=True, faces=[{**f, "person": anna["id"]}, dict(id="abc", person=ny, rect=box2), dict(person=new_person(c, "Kaj"))])
    assert [x["id"] for x in p["faces"]][:2] == [f["id"], "abc"] and c.get("/api/lists").json()["people"]
    assert upload(c, i)[i]["status"] == "uploaded", get_photo(c, i)["error"]
    row = db.one("SELECT * FROM photos WHERE id=?", i)
    aid = row["immich_id"]
    on = lambda: {immich["people"][x["person"]]["name"] if x["person"] else None: x for x in immich["faces"].values() if x["asset"] == aid}
    assert set(on()) == {"Anna", "Ny, [Person] {x}|y"} and on()["Anna"]["src"] == "manual"
    W, H = people.photo_size(row)
    assert abs(on()["Anna"]["box"][0] / W - f["rect"][0]) < 0.002 and on()["Anna"]["size"] == (W, H)

    # Filen har navne og firkanter; kun personen uden firkant bliver til et tag i Immich
    out = json.loads(subprocess.run(["exiftool", "-j", "-struct", "-G1", "-charset", "UTF8", str(config.EXPORT / row["export_path"])], capture_output=True, text=True).stdout)[0]
    reg = out["XMP-mwg-rs:RegionInfo"]
    assert [x["Name"] for x in reg["RegionList"]] == ["Anna", "Ny, [Person] {x}|y"] and reg["AppliedToDimensions"]["W"] == W
    assert abs(reg["RegionList"][1]["Area"]["X"] - 0.76) < 1e-3
    tags = out["XMP-digiKam:TagsList"]
    assert (tags if isinstance(tags, list) else [tags]) == ["Personer/Kaj"] and set(out["XMP-dc:Subject"]) == {"Anna", "Ny, [Person] {x}|y", "Kaj"}

    # Immichs egen genkendelse kommer bagefter: dens ansigt får navnet, og vores overflødige forsvinder
    a = on()["Anna"]
    immich["faces"]["ml1"] = {**a, "person": None, "src": "machine-learning", "box": tuple(v + 3 for v in a["box"])}
    immich["faces"]["ml2"] = {**a, "person": "im-hans1", "src": "machine-learning", "box": (5, 5, 60, 60)}  # et ansigt, vi ikke kender
    from immich_photoscan import immich as api
    api.recheck(i)
    mine = [x for x in immich["faces"].values() if x["asset"] == aid]
    assert len(mine) == 3 and immich["faces"]["ml1"]["person"] == "im-anna" and immich["faces"]["ml2"]["person"] == "im-hans1"
    assert db.one("SELECT immich_state s FROM photos WHERE id=?", i) and get_photo(c, i)["status"] == "uploaded"

    # Ret navnet, og fjern den anden
    hans = [p for p in c.get("/api/lists").json()["people"] if p["name"] == "Hans" and p["linked"]]
    assert patch(c, i, faces=[{**f, "person": hans[1]["id"]}])["status"] == "changed"
    assert upload(c, i)[i]["status"] == "uploaded" and len(immich["assets"]) == 1
    left = [x for x in immich["faces"].values() if x["asset"] == aid]
    assert len(left) == 2 and immich["faces"]["ml1"]["person"] in ("im-hans1", "im-hans2")

    # Ny udgave efter beskæring: ansigtet følger med til det nye billede
    ready(c, s, False)
    b = get_scan_photo(c, s, i)["box"]
    patch(c, i, box={**b, "w": b["w"] * 0.95})
    ready(c, s)
    assert upload(c, i)[i]["status"] == "uploaded"
    aid2 = db.one("SELECT immich_id FROM photos WHERE id=?", i)["immich_id"]
    assert aid2 != aid and [x for x in immich["faces"].values() if x["asset"] == aid2]
    db.execute("UPDATE photos SET deleted=1, immich_id=NULL")


def get_scan_photo(c, s, i):
    return next(p for p in c.get(f"/api/scans/{s['id']}").json()["photos"] if p["id"] == i)


def test_people_merge_and_ambiguity(c, immich):
    db.execute("DELETE FROM people")
    immich["people"] |= {"m1": dict(name="Mor", seen=1), "f1": dict(name="Far", seen=1)}
    c.post("/api/people/sync")
    ids = lambda: {p["name"]: p["id"] for p in c.get("/api/lists").json()["people"]}
    s, i = face_scan(c)
    f = get_photo(c, i)["faces"][0]
    patch(c, i, faces=[{**f, "person": ids()["Mor"]}], date=dict(prec="unknown"), approved=True)
    # Lagt sammen med en anden af samme navn: følger selv med
    del immich["people"]["m1"]
    immich["people"]["m2"] = dict(name="mor", seen=1)
    c.post("/api/people/sync")
    who = get_photo(c, i)["faces"][0]["person"]
    assert db.one("SELECT immich_id FROM people WHERE id=?", who)["immich_id"] == "m2" and not c.get("/api/people").json()["unresolved"]
    # Lagt sammen med en af et andet navn: spørg, og upload ikke før svaret
    del immich["people"]["m2"]
    c.post("/api/people/sync")
    u = c.get("/api/people").json()["unresolved"]
    assert [x["name"] for x in u] == ["mor"] and u[0]["lost"]
    got = upload(c, i)[i]
    assert got["status"] == "failed" and "kobles" in got["error"]
    assert c.post(f"/api/people/{u[0]['id']}/link", json={"target": ids()["Far"]}).status_code == 200
    assert upload(c, i)[i]["status"] == "uploaded" and {x["person"] for x in immich["faces"].values()} == {"f1"}
    # Navn fra før v6, der findes i Immich: foreslå kobling
    old = people.add("FAR")
    patch(c, i, faces=[dict(person=old)])
    assert c.get("/api/people").json()["unresolved"][0]["candidates"] == [ids()["Far"]]
    # Nøglen mangler rettigheder: forklar det, og opret ingen dubletter
    immich["deny"] = "/api/people"
    n = len(immich["people"])
    assert "person.read" in c.post("/api/people/sync").json()["detail"]
    ny = new_person(c, "Helt ny")
    patch(c, i, faces=[{**f, "person": ny}])
    assert "person.read" in upload(c, i)[i]["error"] and len(immich["people"]) == n
    immich["deny"] = None
    assert upload(c, i)[i]["status"] == "uploaded" and len(immich["people"]) == n + 1
    db.execute("UPDATE photos SET deleted=1, immich_id=NULL")


def test_people_in_stacks(c):
    a = new_person(c, "Farfar")
    st = c.post("/api/stacks", json=dict(name="Farfars album", people=[a])).json()["id"]
    s = scan(c, stack_id=st)
    p = s["photos"][0]
    assert [(f["person"], f["rect"]) for f in p["faces"]] == [(a, None)]
    # Sættes personen på et ansigt, forsvinder den uden firkant
    got = patch(c, p["id"], faces=p["faces"] + [dict(person=a, rect=[0.1, 0.1, 0.2, 0.2])])["faces"]
    assert len(got) == 1 and got[0]["rect"]
    db.execute("UPDATE photos SET deleted=1")


def test_names_from_v5_become_people(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    with db.conn() as c:
        c.executescript(db.SCHEMA)
        c.execute("INSERT INTO scans(id, created, status) VALUES(1, '', 'done')")
        for n in ('["Bo", "Åse"]', '["Bo"]', "[]"):
            c.execute("INSERT INTO photos(scan_id, created, updated, box, people) VALUES(1, '', '', '{}', ?)", (n,))
        c.execute("INSERT INTO stacks(name, defaults, created) VALUES('x', ?, '')", (json.dumps({"people": ["Åse", "Ida"]}),))
    db.init()
    db.init()
    names = {x["id"]: x["name"] for x in db.rows("SELECT * FROM people")}
    assert sorted(names.values()) == ["Bo", "Ida", "Åse"]
    ps = db.rows("SELECT * FROM photos ORDER BY id")
    assert [[names[f["person"]] for f in p["faces"]] for p in ps] == [["Bo", "Åse"], ["Bo"], []]
    assert [names[i] for i in db.one("SELECT * FROM stacks")["defaults"]["people"]] == ["Åse", "Ida"]
    # Uploadede fotos må ikke se ændrede ud
    b = meta.bundle({**ps[0], "date_prec": None, "date_base": None})
    assert b["tags"] == ["Personer/Bo", "Personer/Åse"] and "faces" not in b


def test_upload_tag_templates():
    f = lambda have, t, stack=None, day="2026-12-29": meta.upload_tags(have, t, stack, day)
    assert f(["Ferie"], ["Fotoscan/{dato}", "ferie", "Stak/{stak}"]) == ["Ferie", "Fotoscan/2026-12-29"]
    assert f([], ["Stak/{stak}"], "Mors/Fars album") == ["Stak/Mors-Fars album"]
    assert f(["Fotoscan/2026-12-29"], ["Fotoscan/{dato}", "Ny"], day="2027-01-05") == ["Fotoscan/2026-12-29", "Ny"]


def test_tags_on_upload(c, immich):
    assert c.put("/api/settings", json={"tags": ["Fotoscan", " Fotoscan ", ""]}).status_code == 200
    assert c.get("/api/settings").json()["tags"] == ["Fotoscan"]
    s = scan(c)
    ready(c, s)
    a, b, _ = (p["id"] for p in s["photos"])
    for i in (a, b):
        patch(c, i, date=dict(prec="unknown"), approved=True)
    go = lambda ids, tags: (c.post("/api/immich/upload", json={"ids": ids, "tags": tags}), wait(lambda: not db.one("SELECT id FROM photos WHERE upload_state IS NOT NULL")))
    go([a], ["Fotoscan", "Kasse 1"])
    A = immich["assets"][db.one("SELECT immich_id FROM photos WHERE id=?", a)["immich_id"]]
    assert "Kasse 1" in A["xmp"] and get_photo(c, a)["tags"] == ["Fotoscan", "Kasse 1"]
    # Et nyt fælles tag på noget, der allerede er uploadet: samme billede, ét tag mere
    go([a, b], ["Kasse 2"])
    assert "Kasse 2" in A["tags"] and len(immich["assets"]) == 2 and get_photo(c, a)["status"] == "uploaded"
    c.put("/api/settings", json={"tags": []})
    db.execute("UPDATE photos SET deleted=1, immich_id=NULL")


def test_lost_tags_are_restored(c, immich):
    """Immich genlæser metadata i baggrunden og kan tabe et nyt tag."""
    from immich_photoscan import immich as api
    s = scan(c)
    ready(c, s)
    i = s["photos"][0]["id"]
    patch(c, i, date=dict(prec="year", y=1979), tags=["Fotoscan", "Ferie"], approved=True)
    assert upload(c, i)[i]["status"] == "uploaded"
    A = immich["assets"][db.one("SELECT immich_id FROM photos WHERE id=?", i)["immich_id"]]
    assert A["tags"] == {"Fotoscan", "Ferie"}
    state = lambda: get_photo(c, i)["status"]
    # 1: den automatiske kontrol efter upload
    A["tags"] = {"Ferie", "Mit eget"}
    api.recheck(i)
    assert A["tags"] == {"Fotoscan", "Ferie", "Mit eget"}
    # 2: Sammenlign med Immich viser det
    A["tags"].discard("Fotoscan")
    assert c.post("/api/immich/check").json()["untagged"] == 1 and state() == "changed"
    # 3: genupload retter det, og en ren tag-ændring rører ikke resten af metadata
    assert upload(c, i)[i]["status"] == "uploaded"
    assert "Fotoscan" in A["tags"]
    A["tags"].discard("Fotoscan")
    immich["log"].clear()
    assert upload(c, i)[i]["status"] == "uploaded" and "Fotoscan" in A["tags"]
    assert not [x for x in immich["log"] if x[0] in ("PATCH",) or x == ("PUT", f"/api/assets/{A['id']}")]
    # Fjernes et af vores tags her, forsvinder det også dér; andres bliver
    patch(c, i, tags=["Ferie"])
    upload(c, i)
    assert A["tags"] == {"Ferie", "Mit eget"} and len(immich["assets"]) == 1
    db.execute("UPDATE photos SET deleted=1, immich_id=NULL")


def test_base_images_for_big_preview(c):
    s = scan(c, dpi=300)
    p = s["photos"][0]
    i = p["id"]
    info = c.get(f"/api/photos/{i}/base").json()
    size = lambda r: cv2.imdecode(np.frombuffer(r.content, np.uint8), 1).shape[1::-1]
    assert size(c.get(f"/api/photos/{i}/base.jpg?full=1")) == tuple(info["size"]) and len(info["levels"]) == 3
    assert size(c.get(f"/api/photos/{i}/base.jpg"))[0] < info["size"][0]
    # Farver ændrer ikke grundbilledet, men drejning gør
    assert patch(c, i, adj=dict(auto=50))["cut"] == p["cut"]
    assert patch(c, i, quarter=1)["cut"] != p["cut"]
    assert size(c.get(f"/api/photos/{i}/base.jpg?full=1")) == tuple(info["size"][::-1])
    assert len(list(config.CACHE.glob(f"base-{i:06d}-fuld-*.jpg"))) == 1


@pytest.mark.parametrize("passes", [1, 2])
def test_scanner_that_delivers_upside_down(c, monkeypatch, passes):
    page = lid_page((6, 6, 6))
    page[200:900, 200:1200] = (40, 90, 200)
    page[1500:2000, 700:1400] = (200, 160, 40)

    def fake(device, dpi, source, out, progress, cancel, passes=1, tune=None):
        fs = [out / f"{n}.tif" for n in range(passes)]
        for f in fs:
            cv2.imwrite(str(f), page)
        return fs
    monkeypatch.setattr(scanner, "scan", fake)
    raw = lambda s: imaging.read(imaging.raw_path(s["id"]))
    a = scan(c, passes=passes)
    assert (raw(a) == page).all()
    assert c.put("/api/settings", json={"flip": {"demo:0": True}}).status_code == 200
    b = scan(c, passes=passes)
    c.put("/api/settings", json={"flip": {"demo:0": False}})
    assert (raw(b) == page[::-1, ::-1]).all() and imaging.read(imaging.raw_path(b["id"]), deep=True).dtype == (np.uint8 if passes == 1 else np.uint16)
    # Rækkefølgen følger det vendte billede, og en genstart vender det ikke igen
    assert [round(p["box"]["cy"], -2) for p in b["photos"]] == [600, 1800] and db.one("SELECT flip FROM scans WHERE id=?", b["id"])["flip"] == 0
    assert (raw(scan(c, passes=passes)) == page).all()


def test_setting_key_survives_replug():
    k = scanner.setting_key
    assert k("genesys:libusb:001:004") == k("genesys:libusb:003:011") and k("epkowa:interpreter:003:020") == "epkowa:interpreter:*:*"
    assert k("fujitsu:fi-6230Zdj:12345") == "fujitsu:fi-6230Zdj:12345" and k("demo:0") == "demo:0"


def test_undo_state(c):
    s = scan(c)
    state = lambda: [{k: p[k] for k in ("id", "box", "quarter", "adj")} for p in c.get(f"/api/scans/{s['id']}").json()["photos"]]
    put = lambda x: c.put(f"/api/scans/{s['id']}/state", json=x).status_code
    first = state()
    a, b, d = (p["id"] for p in s["photos"])
    patch(c, a, quarter=1, adj=dict(contrast=30), tags=["Ferie"])
    c.post(f"/api/photos/{b}/split", json={"axis": "x"})
    c.delete(f"/api/photos/{d}")
    second = state()
    assert put(first) == 200 and state() == first
    assert get_scan_photo(c, s, a)["tags"] == ["Ferie"]  # oplysninger bliver
    assert put(second) == 200 and state() == second
    c.post(f"/api/scans/{s['id']}/redetect")
    assert put(first) == 200 and state() == first
    o = scan(c)
    assert put([{**first[0], "id": o["photos"][0]["id"]}]) == 400
    ready(c, s)
    assert put(second) == 400


def _framed_page(angle, corner, border, clip):
    """Lyst grå låg med metalkanter i begge sider og et foto skubbet helt ud til kanten."""
    import cv2
    import numpy as np

    r = np.random.default_rng(5)
    H, W, L, R = 1700, 1300, 46, 1300 - 40
    page = np.full((H, W, 3), 150, np.float32)
    for x0, x1, v in ((0, 14, 60), (14, 30, 205), (30, L, 105), (R, R + 12, 100), (R + 12, R + 26, 210), (R + 26, W, 70)):
        page[:, x0:x1] = v
    w, h = 620, 860
    photo = cv2.resize(r.integers(20, 235, (9, 7, 3)).astype(np.uint8), (w - 2 * border, h - 2 * border), interpolation=cv2.INTER_CUBIC)
    photo = cv2.copyMakeBorder(photo, *[border] * 4, cv2.BORDER_CONSTANT, value=(225, 238, 243))
    a = np.radians(angle)
    ew, eh = w * np.cos(a) + h * abs(np.sin(a)), h * np.cos(a) + w * abs(np.sin(a))
    cx = L + ew / 2 - clip if "l" in corner else R - ew / 2 + clip
    cy = eh / 2 - clip if "t" in corner else H / 2
    m = cv2.getRotationMatrix2D((w / 2 - .5, h / 2 - .5), -angle, 1)
    m[:, 2] += (cx - w / 2, cy - h / 2)
    mask = cv2.warpAffine(np.full((h, w), 1, np.float32), m, (W, H))
    mask[:, :L] = mask[:, R:] = 0
    page += (cv2.warpAffine(photo, m, (W, H), borderMode=cv2.BORDER_REPLICATE) - page) * mask[..., None]
    page = np.clip(page + r.normal(0, 1.5, page.shape), 0, 255).astype(np.uint8)
    return page, dict(cx=cx, cy=cy, w=w, h=h, angle=angle)


@pytest.mark.parametrize("corner", ["l", "r", "lt", "rt"])
@pytest.mark.parametrize("angle,clip", [(0, 0), (1.5, 0), (-2, 6)])
@pytest.mark.parametrize("border", [0, 34])
def test_photo_against_the_scanner_edge(corner, angle, clip, border):
    from immich_photoscan import imaging

    page, true = _framed_page(angle, corner, border, clip)
    found = imaging.detect(page)
    assert len(found) == 1
    box = found[0]
    assert abs(box["angle"] - angle) < 0.4
    assert abs(box["w"] - true["w"]) < 24 and abs(box["h"] - true["h"]) < 24
    again = imaging.straighten(page, {**box, "angle": box["angle"] + 1.5})
    assert again and abs(again["angle"] - angle) < 0.4
    if border:
        cut = imaging.trim(page, box)
        assert cut and abs(cut["w"] - (true["w"] - 2 * border)) < 24 and abs(cut["h"] - (true["h"] - 2 * border)) < 24
        assert abs(cut["angle"] - angle) < 0.4
        for _ in range(2):  # flere tryk må ikke æde af billedet
            cut = imaging.trim(page, cut) or cut
        assert cut["w"] > true["w"] - 2 * border - 24 and cut["h"] > true["h"] - 2 * border - 24


def test_empty_page_with_scanner_edges_gives_the_whole_page():
    import numpy as np
    from immich_photoscan import imaging

    page, _ = _framed_page(0, "l", 0, 0)
    page[:] = page[-300:-299]  # kun låg og metalkanter
    page = np.clip(page + np.random.default_rng(1).normal(0, 1.5, page.shape), 0, 255).astype(np.uint8)
    # Uden foto vælges hele siden; metalkanterne må ikke selv blive til fotos
    assert [(b["w"], b["h"]) for b in imaging.detect(page)] == [(1300.0, 1700.0)]


@pytest.mark.parametrize("angle", [0, 0.7, -3, 20, 95])
def test_fit_page_and_cut_empty(angle):
    W, H = 1000, 1400
    r = np.random.default_rng(3)
    for _ in range(40):
        b = dict(cx=float(r.uniform(0, W)), cy=float(r.uniform(0, H)), w=float(r.uniform(200, 1500)), h=float(r.uniform(200, 1500)), angle=float(angle))
        f = imaging.fit_page(b, W, H)
        yy, xx = np.mgrid[5:H:10, 5:W:10]
        t = math.radians(angle)
        def inside(x):
            dx, dy = xx - x["cx"], yy - x["cy"]
            return (abs(dx * math.cos(t) + dy * math.sin(t)) <= x["w"] / 2 + 1e-6) & (abs(dy * math.cos(t) - dx * math.sin(t)) <= x["h"] / 2 + 1e-6)
        assert (inside(b) == inside(f)).all()  # intet scannet går tabt, og intet kommer til
        assert imaging.fit_page(f, W, H) == f
        if not angle:
            assert not imaging.has_empty(f, W, H) and corners(f).min() > -0.01
        k = imaging.cut_empty(f, W, H)
        assert k and not imaging.has_empty(k, W, H)
        q = corners(k)
        assert q.min() > -0.01 and q[:, 0].max() < W + 0.01 and q[:, 1].max() < H + 0.01
    assert imaging.fit_page(dict(cx=-500.0, cy=50.0, w=100.0, h=100.0, angle=float(angle)), W, H) is None
    small = dict(cx=60.0, cy=700.0, w=100.0, h=100.0, angle=0.0)
    assert imaging.fit_page(small, W, H) is small


def test_empty_corners_are_filled_after_the_colors(c):
    s = scan(c)
    i, W, H = s["photos"][0]["id"], s["width"], s["height"]
    straight = patch(c, i, box=dict(cx=300, cy=300, w=1000, h=900, angle=0))
    assert abs(straight["box"]["cx"] - straight["box"]["w"] / 2) < 0.01 and straight["box"]["w"] == 800 and not straight["empty"]
    assert c.post(f"/api/photos/{i}/cut-empty").status_code == 400
    p = patch(c, i, box=dict(cx=390, cy=440, w=800, h=900, angle=6), quarter=1, adj=dict(brightness=-60, contrast=-50))
    assert p["empty"]
    look = lambda: cv2.imdecode(np.frombuffer(c.get(f"/api/photos/{i}/image?size=1600").content, np.uint8), 1).astype(int)
    row = db.one("SELECT * FROM photos WHERE id=?", i)
    key, m = imaging.render_key(row), imaging.page_outline(row, W, H)
    im = look()
    hole = imaging._photo_mask(im.shape, m) == 0
    hole = cv2.erode(hole.astype(np.uint8), np.ones((9, 9))) > 0
    assert hole.sum() > 500 and im[hole].min() > 245
    full = imaging.render_full(row)
    assert (full[imaging._photo_mask(full.shape, m) == 0] == 255).all()
    try:
        assert c.put("/api/settings", json={"fill": "black"}).status_code == 200
        assert look()[hole].max() < 10
        row = db.one("SELECT * FROM photos WHERE id=?", i)
        assert imaging.render_key(row) == key and imaging.look_key(row) == key + "-black"
    finally:
        c.put("/api/settings", json={"fill": "white"})
    # Fyldfarven må ikke flytte Auto: samme niveauer som uden hjørner
    info = c.get(f"/api/photos/{i}/base").json()
    im = imaging.render_preview({**row, "adj": {}}, W)
    ok = imaging._photo_mask(im.shape, m) == 255
    want = [np.percentile(im[ok][:, k], (0.5, 99.5)) for k in (2, 1, 0)]
    assert np.abs(np.array(info["levels"]) - want).max() < 6 and info["fill"] == "white"
    assert c.post(f"/api/photos/{i}/cut-empty").status_code == 200
    assert not patch(c, i)["empty"]


def test_deleted_scan_number_is_not_reused(c):
    a = scan(c)
    ids = {p["id"] for p in a["photos"]}
    assert c.delete(f"/api/scans/{a['id']}").status_code == 200
    b = scan(c)
    assert b["id"] > a["id"] and not ids & {p["id"] for p in b["photos"]}
    assert all(p["key"].endswith(p["cut"][-7:]) for p in b["photos"])


@pytest.mark.parametrize("gap", [0, 3, 10])
@pytest.mark.parametrize("angle", [0, 2])
def test_photos_against_each_other_and_the_edge(gap, angle):
    """Et foto ved scanningens kant med et kort klods op ad siden: et L, der skal blive til to."""
    r = np.random.default_rng(2)
    page = np.full((2400, 1700, 3), (252, 250, 246), np.uint8)
    pic = lambda w, h, lo, hi: cv2.resize(r.integers(lo, hi, (h // 90, w // 90, 3)).astype(np.uint8), (w, h), interpolation=cv2.INTER_CUBIC)
    page[0:1150, 480:1290] = pic(810, 1150, 60, 210)
    page[750:1440, 1290 + gap:1700] = pic(410 - gap, 690, 10, 90)
    M = cv2.getRotationMatrix2D((850, 700), -angle, 1)
    page = cv2.warpAffine(page, M, (1700, 2400), borderValue=(252, 250, 246))
    page = np.clip(page + r.normal(0, 1.2, page.shape), 0, 255).astype(np.uint8)
    found = sorted(imaging.detect(page), key=lambda b: b["cx"])
    assert len(found) == 2
    assert abs(found[0]["w"] - 810) < 25 and abs(found[0]["h"] - 1150) < 45 and abs(found[1]["h"] - 690) < 25
    assert all(abs(b["angle"] - angle) < 0.6 for b in found)


def test_photo_with_a_pale_corner_is_not_cut():
    """Samme omrids som to fotos, men uden kant imellem."""
    r = np.random.default_rng(4)
    page = np.full((2400, 1700, 3), (252, 250, 246), np.uint8)
    pic = cv2.resize(r.integers(60, 200, (6, 5, 3)).astype(np.uint8), (1000, 1200), interpolation=cv2.INTER_CUBIC)
    pic[:500, 600:] = (252, 250, 246)
    page[600:1800, 300:1300] = pic
    page = np.clip(page + r.normal(0, 1.2, page.shape), 0, 255).astype(np.uint8)
    assert len(imaging.detect(page)) == 1


@pytest.fixture
def canoscan(monkeypatch, tmp_path):
    """A simulated CanoScan 9000F that follows the same rules as SANE's pixma driver."""
    exe = tmp_path / "scanimage"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).parent / "fake_scanimage.py"}" "$@"\n')
    exe.chmod(0o755)
    monkeypatch.setitem(scanner.ENV, "PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setitem(scanner.ENV, "FAKE_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    scanner.devices(True)
    yield lambda: [json.loads(x) for x in (tmp_path / "log").read_text().splitlines() if "-A" not in x and "-f" not in x]
    monkeypatch.undo()
    scanner._opts.clear()
    scanner.devices(True)


PIXMA, TPU = "pixma:04A91908_TEST", "Transparency Unit"


def frames(c, s, **kw):
    r = c.post(f"/api/scans/{s['id']}/frames", json=kw)
    assert r.status_code == 200, r.text
    wait(lambda: not c.get("/api/status").json()["job"]["active"], 120)
    return [c.get(f"/api/scans/{db.one('SELECT scan_id FROM photos WHERE id=?', p['id'])['scan_id']}").json() for p in s["photos"]]


@pytest.mark.parametrize("flip", [False, True], ids=["normal", "180"])
def test_slides(c, canoscan, monkeypatch, flip):
    o = c.get("/api/scanners/options", params={"device": PIXMA, "source": TPU}).json()
    assert o["dpis"][-1] == 9600 and o["films"] == [TPU] and o["ir"] == ["mode", "Infrared"]
    c.put("/api/settings", json={"flip": {scanner.setting_key(PIXMA): flip}})
    s = scan(c, device=PIXMA, source=TPU, dpi=75)
    assert s["status"] == "done" and len(s["photos"]) == 3, s["error"]  # not the empty place or the calibration window
    assert s["dpi"] == 300 and s["area"]["ir"]
    assert c.post(f"/api/scans/{s['id']}/ready", json={"ready": True}).status_code == 400
    assert c.post(f"/api/scans/{s['id']}/frames", json=dict(dpi=1234, keep=1234)).status_code == 400
    first = s["photos"][0]["id"]
    patch(c, first, description="Kop", adj={"auto": 30})
    new = frames(c, s, dpi=2400, keep=1200, dust=True)
    assert c.get(f"/api/scans/{s['id']}").status_code == 404  # the preview is gone
    for a, n in zip(s["photos"], new):
        p = n["photos"][0]
        assert n["ready"] and n["status"] == "done" and n["dpi"] == 1200 and not n["error"] and p["dust"] and p["adj"]["dust"] == 1 and p["id"] == a["id"]
        raw = imaging.read(imaging.raw_path(n["id"]), deep=True)
        assert raw.dtype == np.uint16 and 1.5e6 < raw.shape[0] * raw.shape[1] < 2.6e6
        # The frame still surrounds the picture, although this part of the glass is 0.5 mm off: lit inside, dark just outside
        size = lambda d: imaging.extract(raw, {**p["box"], "w": p["box"]["w"] + d, "h": p["box"]["h"] + d}).max(axis=2) / 65535
        edge = lambda x: np.concatenate([x[0], x[-1], x[:, 0], x[:, -1]])
        assert np.median(edge(size(0))) > 0.1 and np.percentile(edge(size(50)), 90) < 0.1
    got = {p["id"]: p for n in new for p in n["photos"]}[first]
    assert got["description"] == "Kop" and got["adj"]["auto"] == 30
    # Dust is gone, and comes back when it is turned off
    p = db.one("SELECT * FROM photos WHERE id=?", first)
    clean, dirty = (imaging.render_full({**p, "adj": {"dust": d}}).astype(int) for d in (1, 0))
    changed = np.abs(clean - dirty).max(axis=2) > 25
    assert 0.0005 < changed.mean() < 0.02
    assert imaging.render_key(p) != imaging.render_key({**p, "adj": {**p["adj"], "dust": 0}})
    # The source has to come before the mode, and both before the resolution. Otherwise the driver falls back to 300 DPI.
    for a in canoscan():
        assert a.index("--source") < a.index("--mode") < a.index("--resolution")
    c.put("/api/settings", json={"flip": {scanner.setting_key(PIXMA): False}})


def test_film_that_blocks_infrared(c, canoscan, monkeypatch):
    s = scan(c, device=PIXMA, source=TPU, dpi=300)
    for p in s["photos"][1:]:
        c.delete(f"/api/photos/{p['id']}")
    s = c.get(f"/api/scans/{s['id']}").json()
    monkeypatch.setitem(scanner.ENV, "FAKE_KODACHROME", "1")
    n = frames(c, s, dpi=1200, keep=1200, dust=True)[0]
    assert n["status"] == "done" and "Kodachrome" in n["error"] and not n["photos"][0]["dust"] and not n["photos"][0]["adj"]["dust"]
    monkeypatch.delitem(scanner.ENV, "FAKE_KODACHROME")


def test_prints_in_high_resolution(c, canoscan):
    s = scan(c, device=PIXMA, source="Flatbed", dpi=2400)
    assert s["dpi"] == 300 and s["area"] and len(s["photos"]) == 1
    r = c.post(f"/api/scans/{s['id']}/frames", json=dict(dpi=4800, keep=4800))
    assert r.status_code == 400 and "4800" in r.json()["detail"]  # larger than one image can be
    n = frames(c, s, dpi=1200, keep=1200)[0]
    w = n["photos"][0]["box"]["w"] / 1200 * 25.4
    assert n["photos"][0]["dust"] is False and abs(w - 90) < 1


def test_stopped_frame_scan_keeps_the_rest(c, canoscan, monkeypatch):
    s = scan(c, device=PIXMA, source=TPU, dpi=300)
    real, n = scanner.grab, []

    def grab(*a, **k):
        n.append(1)
        if len(n) == 2:
            raise scanner.ScanError("Scanneren røg af")
        return real(*a, **k)

    monkeypatch.setattr(scanner, "grab", grab)
    c.post(f"/api/scans/{s['id']}/frames", json=dict(dpi=600, keep=600))
    wait(lambda: not c.get("/api/status").json()["job"]["active"])
    left = c.get(f"/api/scans/{s['id']}").json()
    assert len(left["photos"]) == 2 and left["error"] == "Scanneren røg af" and not left["ready"]
    assert c.delete(f"/api/scans/{s['id']}").status_code == 200


LOCALES = Path(config.__file__).parent / "static/locales"


def test_every_text_is_translated():
    keys = set()
    src = LOCALES.parent.parent
    for f, pat in [(f, r"\bt\('((?:[^'\\]|\\.)*)'") for f in src.glob("static/*.js")] + [(f, r'\btr\("((?:[^"\\]|\\.)*)"') for f in src.glob("*.py")] + \
                  [(f, r"\{\{(.+?)\}\}") for f in src.glob("static/*.html")]:
        keys |= set(re.findall(pat, f.read_text("utf-8"))) - {"LANG"}
    assert len(keys) > 300
    holes = lambda s: sorted(re.findall(r"\{\w+\}", s))
    for lang in set(i18n.LANGUAGES) - {"en"}:
        texts = json.loads((LOCALES / f"{lang}.json").read_text("utf-8"))
        assert set(texts) == keys, (lang, set(texts) ^ keys)
        for en, x in texts.items():
            assert x.strip() and holes(en) == holes(x), (lang, en)
    assert {f.stem for f in LOCALES.glob("*.json")} == set(i18n.LANGUAGES) == set(i18n.WRITTEN)


@pytest.mark.parametrize("lang,date,tag,wrong", [
    ("en", "Circa 3 June 1984", "People/Bo", "Enter a name."), ("da", "Ca. 3. juni 1984", "Personer/Bo", "Skriv et navn."), ("de", "Ca. 3. Juni 1984", "Personen/Bo", "Gib einen Namen ein."),
    ("fr", "Env. 3 juin 1984", "Personnes/Bo", "Saisissez un nom."), ("es", "Aprox. 3 de junio de 1984", "Personas/Bo", "Escribe un nombre.")])
def test_languages(c, lang, date, tag, wrong):
    before = i18n.meta_lang()
    try:
        assert c.put("/api/settings", json={"lang": lang, "meta_lang": lang}).status_code == 200
        r = c.get("/")
        assert f'lang="{lang}"' in r.text and "{{" not in r.text and "{{" not in c.get("/login").text
        assert c.post("/api/people", json={"name": " "}).json()["detail"] == wrong
        p = dict(date_prec="day", y=1984, m=6, d=3, circa=1, tags=[])
        assert meta.date_text(p) == date and meta.all_tags(p, None, ["Bo"]) == [tag]
        assert c.put("/api/settings", json={"lang": "xx"}).status_code == 422
    finally:
        c.put("/api/settings", json={"lang": "da", "meta_lang": before})


def test_app_language_does_not_touch_uploaded_photos(c, immich):
    s = scan(c)
    i = s["photos"][0]["id"]
    patch(c, i, date=dict(prec="month", y=1984, m=6), faces=[dict(person=new_person(c, "Bo"))])
    ready(c, s)
    assert upload(c, i)[i]["status"] == "uploaded"
    try:
        c.put("/api/settings", json={"lang": "en"})
        assert get_photo(c, i)["status"] == "uploaded" and get_photo(c, i)["full_description"] == "Juni 1984"
        c.put("/api/settings", json={"meta_lang": "en"})
        assert get_photo(c, i)["status"] == "changed"
        assert upload(c, i)[i]["status"] == "uploaded"
        A = immich["assets"][get_photo(c, i)["immich_url"].split("/")[-1]] if "assets" in immich else None
        assert A is None or ("People/Bo" in A["tags"] and "Personer/Bo" not in A["tags"])
    finally:
        c.put("/api/settings", json={"lang": "da", "meta_lang": "da"})


def test_first_language(tmp_path, monkeypatch):
    """New installations start in English; those from before v18 stay Danish."""
    for name, old in (("new", False), ("old", True)):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(config, "DATA", tmp_path / name)
        if old:
            with db.conn() as x:
                x.executescript(db.SCHEMA)
                x.execute("INSERT INTO scans(id, created, status) VALUES(1, '', 'done')")
        db.init()
        i18n.reset()
        assert (i18n.lang(), i18n.meta_lang()) == (("da", "da") if old else ("en", "en"))
    i18n.reset()


def test_place_search_is_cached_and_identified(c, monkeypatch):
    seen = []

    def get(url, **kw):
        seen.append(kw["headers"]["User-Agent"])
        return httpx.Response(200, json=[dict(display_name="Viborg", lat="56.4", lon="9.4")], request=httpx.Request("GET", url))

    monkeypatch.setattr("immich_photoscan.app.httpx.get", get)
    assert c.get("/api/geocode", params={"q": "Viborg "}).json() == c.get("/api/geocode", params={"q": "viborg"}).json() == [dict(name="Viborg", lat=56.4, lon=9.4)]
    assert len(seen) == 1 and seen[0].startswith("immich-photoscan/") and "github.com" in seen[0]
    monkeypatch.setattr(config, "NOMINATIM", "")
    assert c.get("/api/geocode", params={"q": "Aarhus"}).status_code == 503


def test_old_setting_names_still_work():
    code = "from immich_photoscan import config as c; print(c.PORT, c.PASSWORD, c.JPEG_QUALITY)"
    env = {k: v for k, v in os.environ.items() if "PHOTOSCAN" not in k} | dict(FOTOSCAN_PORT="8123", FOTOSCAN_PASSWORD="old", PHOTOSCAN_PASSWORD="new", PHOTOSCAN_JPEG_QUALITY="")
    assert subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout.split() == ["8123", "new", "95"]


def test_deleting_never_touches_immich(c, immich):
    s = scan(c)
    ids = [p["id"] for p in s["photos"]]
    ready(c, s)
    assert upload(c, ids[0])[ids[0]]["status"] == "uploaded"
    assert len(immich["assets"]) == 1
    before = json.dumps(immich["assets"], default=str)
    raw = imaging.raw_path(s["id"])
    seen = len(immich["log"])

    assert c.post("/api/photos/delete", json={"ids": ids[:2]}).status_code == 200
    left = {p["id"] for p in c.get("/api/photos").json()}
    assert not left & set(ids[:2]) and ids[2] in left and raw.exists()
    assert c.post("/api/photos/restore", json={"ids": ids[:2]}).status_code == 200
    assert get_photo(c, ids[0])["status"] == "uploaded"
    assert c.post("/api/photos/delete", json={"ids": [ids[0], 999999]}).status_code == 404  # all or none
    assert get_photo(c, ids[0])

    db.update("photos", ids[1], upload_state="queued-by-test")
    assert c.delete(f"/api/scans/{s['id']}").status_code == 400
    assert c.post("/api/photos/delete", json={"ids": ids}).status_code == 400
    db.update("photos", ids[1], upload_state=None)
    assert c.delete(f"/api/scans/{s['id']}").status_code == 200
    assert not raw.exists() and not {p["id"] for p in c.get("/api/photos").json()} & set(ids)
    assert json.dumps(immich["assets"], default=str) == before
    assert not [x for x in immich["log"][seen:] if "DELETE" in str(x)]


def test_last_used_scanner_is_marked(c):
    scan(c)
    ds = c.get("/api/scanners").json()
    assert [d["used"] for d in ds if d["id"].startswith("demo")] == [True] and all(d["key"] for d in ds)


def test_full_resolution_photo(c):
    s = scan(c)
    p = s["photos"][0]
    r = c.get(f"/api/photos/{p['id']}/image?full=1")
    im = cv2.imdecode(np.frombuffer(r.content, np.uint8), 1)
    assert r.status_code == 200 and abs(im.shape[1] - p["box"]["w"]) <= 1 and abs(im.shape[0] - p["box"]["h"]) <= 1
    first = list(config.CACHE.glob(f"foto-{p['id']:06d}-full-*"))
    patch(c, p["id"], quarter=1)
    im = cv2.imdecode(np.frombuffer(c.get(f"/api/photos/{p['id']}/image?full=1").content, np.uint8), 1)
    assert abs(im.shape[0] - p["box"]["w"]) <= 1
    now = list(config.CACHE.glob(f"foto-{p['id']:06d}-full-*"))
    assert len(first) == len(now) == 1 and first != now


def test_required_fields(c, immich):
    s = scan(c)
    i = s["photos"][0]["id"]
    ready(c, s)
    put = lambda **kw: c.put("/api/settings", json={"required": kw})
    approve = lambda: c.patch(f"/api/photos/{i}", json={"approved": True})
    try:
        assert c.get("/api/lists").json()["required"] == dict(date="unknown", place="", people="", description="")
        assert approve().status_code == 400 and get_photo(c, i)["missing"] == ["date"]  # as before v21
        patch(c, i, date=dict(prec="unknown"))
        assert put(date="yes", place="unknown", people="yes", description="unknown").status_code == 200
        assert get_photo(c, i)["missing"] == ["date", "place", "people", "description"]
        assert "Sted" in approve().json()["detail"]
        # Unknown is only accepted where it is allowed
        p = patch(c, i, date=dict(prec="year", y=1980), skipped=["place", "people", "description"])
        assert p["missing"] == ["people"] and p["skipped"] == ["description", "people", "place"]
        bo = new_person(c, "Bo Required")
        p = patch(c, i, faces=[dict(person=bo)])
        assert p["missing"] == [] and p["skipped"] == ["description", "place"]
        assert approve().json()["approved"]
        assert upload(c, i)[i]["status"] == "uploaded"
        # Unknown is never sent anywhere, and filling in the field removes the mark
        assert "ukendt" not in json.dumps(immich["assets"], default=str).lower()
        place = c.post("/api/places", json=dict(label=f"Required place {time.time()}", lat=56, lon=9)).json()["id"]
        p = patch(c, i, place_id=place)
        assert p["skipped"] == ["description"] and p["approved"]
        # Removing something required means it has to be approved again; other edits do not
        assert patch(c, i, tags=["x"])["approved"]
        p = patch(c, i, place_id=None)
        assert p["missing"] == ["place"] and not p["approved"]
        assert put(place="maybe").status_code == 422
        # Stricter rules do not undo earlier approvals
        patch(c, i, skipped=["place", "description"], approved=True)
        put(description="yes")
        assert get_photo(c, i)["approved"] and patch(c, i, tags=[])["approved"]
        # Everything optional: can be approved empty
        put(date="", place="", people="", description="")
        j = s["photos"][1]["id"]
        assert c.patch(f"/api/photos/{j}", json={"approved": True}).status_code == 200
        assert upload(c, j)[j]["status"] == "uploaded"
    finally:
        put(date="unknown", place="", people="", description="")


def test_local_people_can_be_corrected_and_deleted(c, immich):
    for x in c.get("/api/people").json()["local"]:
        assert c.delete(f"/api/people/{x['id']}").status_code == 200
    immich["people"]["bo"] = dict(name="Bo Immich", birth=None, seen=1)
    assert c.post("/api/people/sync").status_code == 200
    s = scan(c)
    a, b = (p["id"] for p in s["photos"][:2])
    box = [0.2, 0.2, 0.2, 0.2]
    kim, bo = new_person(c, "Kmi"), new_person(c, "Bo Imich")
    patch(c, a, faces=[dict(person=kim, rect=box), dict(person=bo)])
    st = c.post("/api/stacks", json=dict(name=f"People {time.time()}", people=[kim])).json()["id"]
    ready(c, s)
    local = lambda: {x["name"]: x for x in c.get("/api/people").json()["local"]}
    assert local()["Kmi"]["photos"] == 1 and "Bo Immich" not in local()
    rename = lambda i, name, **kw: c.put(f"/api/people/{i}", json=dict(name=name, **kw))

    assert rename(kim, "  Kim  Ny ").json() == {"same": None} and "Kim Ny" in local()
    assert rename(kim, " ").status_code == 400
    # A name someone in Immich already has: nothing is saved until the user has chosen
    target = rename(bo, "bo immich").json()["same"]
    assert target and "Bo Imich" in local()
    assert c.post(f"/api/people/{bo}/link", json={"target": target}).status_code == 200
    assert target in {f["person"] for f in get_photo(c, a)["faces"]} and "Bo Imich" not in local()
    # Two local people can be merged or both kept
    two = new_person(c, "Kim To")
    assert rename(two, "Kim Ny").json()["same"] == kim
    assert rename(two, "Kim Ny", both=True).json() == {"same": None}
    assert c.post(f"/api/people/{two}/link", json={"target": kim}).status_code == 200

    # Once in Immich, name and existence belong there
    patch(c, a, date=dict(prec="year", y=1980), approved=True)
    assert upload(c, a)[a]["status"] == "uploaded"
    assert "Kim Ny" in [x["name"] for x in immich["people"].values()] and "Kim Ny" not in local()
    assert rename(kim, "Andet").status_code == 400 and c.delete(f"/api/people/{kim}").status_code == 400
    key = next(k for k, x in immich["people"].items() if x["name"] == "Kim Ny")
    immich["people"][key]["name"] = "Kim Rettet"
    c.post("/api/people/sync")
    assert db.one("SELECT name FROM people WHERE id=?", kim)["name"] == "Kim Rettet" and get_photo(c, a)["status"] == "uploaded"

    # Delete: the box stays without a name, the batch forgets the person, and a required field has to be looked at again
    fejl = new_person(c, "Fejl")
    try:
        c.put("/api/settings", json={"required": {"people": "yes"}})
        patch(c, b, date=dict(prec="year", y=1981), faces=[dict(person=fejl, rect=box)], approved=True)
        db.update("stacks", st, defaults={**db.one("SELECT defaults FROM stacks WHERE id=?", st)["defaults"], "people": [kim, fejl]})
        db.update("photos", b, upload_state="test")
        assert c.delete(f"/api/people/{fejl}").status_code == 400
        db.update("photos", b, upload_state=None)
        assert c.delete(f"/api/people/{fejl}").status_code == 200
        p = get_photo(c, b)
        assert [f["person"] for f in p["faces"] if f["rect"]].count(None) >= 1 and not [f for f in p["faces"] if f["person"] == fejl]
        assert not p["approved"] and get_photo(c, a)["approved"]
        assert db.one("SELECT defaults FROM stacks WHERE id=?", st)["defaults"]["people"] == [kim] and "Fejl" not in local()
    finally:
        c.put("/api/settings", json={"required": {"people": ""}})
