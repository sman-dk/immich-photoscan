import os
from pathlib import Path


def _load_env():
    f = Path(os.environ.get("PHOTOSCAN_ENV") or os.environ.get("FOTOSCAN_ENV", ".env"))
    if not f.is_file():
        return
    for line in f.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


_load_env()


def E(name, default=""):
    """PHOTOSCAN_X, or FOTOSCAN_X as it was called before v18. Empty means the default."""
    old = name.replace("PHOTOSCAN_", "FOTOSCAN_")
    return os.environ.get(name) or os.environ.get(old) or default


def _system_zone():
    """The computer's own time zone, e.g. Europe/Berlin."""
    p = os.path.realpath("/etc/localtime")
    return p.split("/zoneinfo/", 1)[1] if "/zoneinfo/" in p else "UTC"


DATA = Path(E("PHOTOSCAN_DATA", "data")).resolve()
HOST = E("PHOTOSCAN_HOST", "127.0.0.1")
PORT = int(E("PHOTOSCAN_PORT", "8090"))
PASSWORD = E("PHOTOSCAN_PASSWORD", "")
DEMO = E("PHOTOSCAN_DEMO", "0") == "1"
TIMEZONE = E("PHOTOSCAN_TIMEZONE", _system_zone())
JPEG_QUALITY = int(E("PHOTOSCAN_JPEG_QUALITY", "95"))
IMMICH_URL = E("IMMICH_URL", "").rstrip("/").removesuffix("/api")
IMMICH_KEY = E("IMMICH_API_KEY", "")
NOMINATIM = E("NOMINATIM_URL", "https://nominatim.openstreetmap.org").rstrip("/")
if NOMINATIM.lower() == "off":
    NOMINATIM = ""

RAW, EXPORT, CACHE, TMP, BACKUP = (DATA / n for n in ("raw", "export", "cache", "tmp", "backup"))


def make_dirs():
    for d in (RAW, EXPORT, CACHE, TMP, BACKUP):
        d.mkdir(parents=True, exist_ok=True)
