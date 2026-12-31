"""Languages. Texts are written in English in the code and looked up in static/locales/<language>.json.

There are two choices: the language of the app (lang), and the language of what is written to Immich and the files
(meta_lang). They are separate, because changing the second one changes dates and tags on every uploaded photo."""
import json
from functools import lru_cache
from pathlib import Path

from . import db

LANGUAGES = {"en": "English", "da": "Dansk", "de": "Deutsch", "es": "Español", "fr": "Français"}

# What the app itself writes in descriptions, tags and file names
WRITTEN = {
    "en": dict(months="January February March April May June July August September October November December", month="{m} {y}", day="{d} {m} {y}", circa="circa {s}",
               people="People", places="Places", unknown="Date unknown", undated="undated", photo="photo"),
    "da": dict(months="januar februar marts april maj juni juli august september oktober november december", month="{m} {y}", day="{d}. {m} {y}", circa="ca. {s}",
               people="Personer", places="Steder", unknown="Dato ukendt", undated="uden-dato", photo="foto"),
    "de": dict(months="Januar Februar März April Mai Juni Juli August September Oktober November Dezember", month="{m} {y}", day="{d}. {m} {y}", circa="ca. {s}",
               people="Personen", places="Orte", unknown="Datum unbekannt", undated="ohne-datum", photo="foto"),
    "es": dict(months="enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre", month="{m} de {y}", day="{d} de {m} de {y}", circa="aprox. {s}",
               people="Personas", places="Lugares", unknown="Fecha desconocida", undated="sin-fecha", photo="foto"),
    "fr": dict(months="janvier février mars avril mai juin juillet août septembre octobre novembre décembre", month="{m} {y}", day="{d} {m} {y}", first="1er", circa="env. {s}",
               people="Personnes", places="Lieux", unknown="Date inconnue", undated="sans-date", photo="photo"),
}
_chosen = {}


@lru_cache
def _texts(lang):
    return json.loads((Path(__file__).parent / "static/locales" / f"{lang}.json").read_text("utf-8"))


def _setting(key):
    if key not in _chosen:
        v = db.setting(key, "en")
        _chosen[key] = v if v in LANGUAGES else "en"
    return _chosen[key]


def lang():
    return _setting("lang")


def meta_lang():
    return _setting("meta_lang")


def choose(**kw):
    """choose(lang="da") saves the language of the app; meta_lang works the same way."""
    for k, v in kw.items():
        db.set_setting(k, v)
        _chosen.pop(k, None)


def reset():
    _chosen.clear()


def tr(text, **values):
    s = _texts(lang()).get(text, text)
    for k, v in values.items():
        s = s.replace("{%s}" % k, str(v))
    return s
