import json
from pathlib import Path

from dobriy.config import DEFAULT_LANGUAGE, LANGUAGES

LOCALES = Path(__file__).parent / "locales"
LANGUAGE_NAMES = {
    "ru": "Русский",
    "uk": "Українська",
    "en": "English",
    "es": "Español",
    "de": "Deutsch",
    "fr": "Français",
    "it": "Italiano",
}
ALIASES = {"be": "ru", "kk": "ru"}

_catalogs = {lang: json.loads((LOCALES / f"{lang}.json").read_text("utf-8")) for lang in LANGUAGES}


def pick_language(code: str | None) -> str:
    code = (code or "").lower().split("-")[0]
    code = ALIASES.get(code, code)
    return code if code in LANGUAGES else DEFAULT_LANGUAGE


def t(lang: str, key: str, **values) -> str:
    text = _catalogs.get(lang, {}).get(key) or _catalogs[DEFAULT_LANGUAGE][key]
    return text.format(**values) if values else text


def default_stopwords(lang: str) -> list[str]:
    return list(_catalogs.get(lang, {}).get("_stopwords") or _catalogs[DEFAULT_LANGUAGE]["_stopwords"])
