"""SQLite. One short connection per operation; WAL, so reads do not wait for writes."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

LOCK = threading.RLock()  # serialises read-then-write sequences in this process
_rev = 0

SCHEMA = """
CREATE TABLE IF NOT EXISTS stacks(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, defaults TEXT NOT NULL DEFAULT '{}', created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS places(
  id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE COLLATE NOCASE, lat REAL NOT NULL, lon REAL NOT NULL, used_at TEXT);
CREATE TABLE IF NOT EXISTS scans(
  id INTEGER PRIMARY KEY, created TEXT NOT NULL, device TEXT, scanner TEXT, dpi INTEGER, source TEXT,
  stack_id INTEGER REFERENCES stacks(id), status TEXT NOT NULL, error TEXT, width INTEGER, height INTEGER);
CREATE TABLE IF NOT EXISTS photos(
  id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans(id), stack_id INTEGER REFERENCES stacks(id),
  created TEXT NOT NULL, updated TEXT NOT NULL,
  box TEXT NOT NULL, quarter INTEGER NOT NULL DEFAULT 0, adj TEXT NOT NULL DEFAULT '{}',
  date_prec TEXT, y INTEGER, m INTEGER, d INTEGER, circa INTEGER NOT NULL DEFAULT 0,
  date_base TEXT, seq INTEGER NOT NULL DEFAULT 0, date_set_at TEXT,
  description TEXT NOT NULL DEFAULT '', place_id INTEGER REFERENCES places(id),
  people TEXT NOT NULL DEFAULT '[]', tags TEXT NOT NULL DEFAULT '[]', album TEXT NOT NULL DEFAULT '',
  approved INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
  phash TEXT, phash_key TEXT, dup_ok TEXT NOT NULL DEFAULT '[]',
  export_path TEXT, export_key TEXT,
  immich_id TEXT, immich_state TEXT NOT NULL DEFAULT '{}', immich_missing INTEGER NOT NULL DEFAULT 0,
  upload_state TEXT, upload_error TEXT);
CREATE TABLE IF NOT EXISTS people(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, immich_id TEXT UNIQUE, birth TEXT, hidden INTEGER NOT NULL DEFAULT 0,
  thumb TEXT, used_at TEXT, confirm INTEGER NOT NULL DEFAULT 0, lost INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS settings(id TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS photos_scan ON photos(scan_id);
CREATE INDEX IF NOT EXISTS photos_date ON photos(date_base);
"""
JSON_COLS = {"faces", "value", "box", "adj", "people", "tags", "defaults", "immich_state", "dup_ok", "skipped", "area"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@contextmanager
def conn():
    c = sqlite3.connect(config.DATA / "fotoscan.db", timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    with conn() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        if "area" not in [r["name"] for r in c.execute("PRAGMA table_info(scans)")]:
            c.execute("ALTER TABLE scans ADD COLUMN area TEXT")  # a preview whose frames will be scanned one by one
            c.execute("ALTER TABLE scans ADD COLUMN dust INTEGER NOT NULL DEFAULT 0")  # 1 = there is an infrared map of the dust
        if "flip" not in [r["name"] for r in c.execute("PRAGMA table_info(scans)")]:
            c.execute("ALTER TABLE scans ADD COLUMN flip INTEGER NOT NULL DEFAULT 0")  # 1 = still has to be turned
        if "ready" not in [r["name"] for r in c.execute("PRAGMA table_info(scans)")]:
            c.execute("ALTER TABLE scans ADD COLUMN ready INTEGER NOT NULL DEFAULT 0")
            # Scans that have already been worked on count as prepared
            c.execute("""UPDATE scans SET ready=1 WHERE id IN (SELECT scan_id FROM photos WHERE deleted=0
                         AND (approved=1 OR immich_id IS NOT NULL OR date_set_at IS NOT NULL OR description!='' OR people!='[]'))""")
        if not c.execute("SELECT 1 FROM settings WHERE id='lang'").fetchone():
            # The app was only available in Danish before v18, and uploaded photos must not suddenly look changed
            first = "da" if c.execute("SELECT 1 FROM scans LIMIT 1").fetchone() else "en"
            c.executemany("INSERT INTO settings(id, value) VALUES(?, ?)", [("lang", json.dumps(first)), ("meta_lang", json.dumps(first))])
        if "faces" not in [r["name"] for r in c.execute("PRAGMA table_info(photos)")]:
            _people_from_names(c)
        if "skipped" not in [r["name"] for r in c.execute("PRAGMA table_info(photos)")]:
            c.execute("ALTER TABLE photos ADD COLUMN skipped TEXT NOT NULL DEFAULT '[]'")  # fields deliberately marked as unknown


def _people_from_names(c):
    """v6: names became people. The people column is kept as is, so v5 can still run."""
    c.execute("ALTER TABLE photos ADD COLUMN faces TEXT NOT NULL DEFAULT '[]'")
    c.execute("ALTER TABLE photos ADD COLUMN faces_key TEXT")
    ids = {}

    def person(name):
        if name not in ids:
            ids[name] = c.execute("INSERT INTO people(name) VALUES(?)", (name,)).lastrowid
        return ids[name]

    for r in c.execute("SELECT id, people FROM photos WHERE people!='[]' ORDER BY id").fetchall():
        faces = [dict(id=f"n{i}", person=person(n), box=None) for i, n in enumerate(json.loads(r["people"]))]
        c.execute("UPDATE photos SET faces=? WHERE id=?", (json.dumps(faces), r["id"]))
    for r in c.execute("SELECT id, defaults FROM stacks").fetchall():
        d = json.loads(r["defaults"])
        if d.get("people"):
            d["people"] = [person(n) if isinstance(n, str) else n for n in d["people"]]
            c.execute("UPDATE stacks SET defaults=? WHERE id=?", (json.dumps(d, ensure_ascii=False), r["id"]))


def _dec(row):
    return {k: (json.loads(row[k]) if k in JSON_COLS and row[k] else row[k]) for k in row.keys()}


def _enc(v):
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v


def rows(sql, *a):
    with conn() as c:
        return [_dec(r) for r in c.execute(sql, a)]


def one(sql, *a):
    r = rows(sql, *a)
    return r[0] if r else None


def bump():
    global _rev
    _rev += 1


def rev():
    return _rev


# Table and column names only ever come from the code, never from the client.
def insert(table, **v):
    with LOCK, conn() as c:
        if table in ("scans", "photos"):  # a deleted number must not be reused: the browser may have cached the old image
            last = c.execute("SELECT value FROM settings WHERE id=?", (f"last_{table}",)).fetchone()
            v["id"] = max(int(last[0]) if last else 0, c.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]) + 1
            c.execute("INSERT INTO settings(id, value) VALUES(?, ?) ON CONFLICT(id) DO UPDATE SET value=excluded.value", (f"last_{table}", str(v["id"])))
        i = c.execute(f"INSERT INTO {table}({','.join(v)}) VALUES({','.join('?' * len(v))})",
                      [_enc(x) for x in v.values()]).lastrowid
    bump()
    return i


def update(table, id_, **v):
    with LOCK, conn() as c:
        c.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in v)} WHERE id=?", [_enc(x) for x in v.values()] + [id_])
    bump()


def setting(name, default):
    r = one("SELECT value FROM settings WHERE id=?", name)
    return r["value"] if r else default


def set_setting(name, value):
    execute("INSERT INTO settings(id, value) VALUES(?, ?) ON CONFLICT(id) DO UPDATE SET value=excluded.value", name, json.dumps(value, ensure_ascii=False))


def execute(sql, *a):
    with LOCK, conn() as c:
        c.execute(sql, a)
    bump()


def backup():
    dest = config.BACKUP / f"fotoscan-{datetime.now():%Y-%m-%d}.db"
    if dest.exists():
        return
    tmp = dest.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    src, dst = sqlite3.connect(config.DATA / "fotoscan.db"), sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    tmp.rename(dest)
    for old in sorted(config.BACKUP.glob("fotoscan-*.db"))[:-7]:
        old.unlink()
