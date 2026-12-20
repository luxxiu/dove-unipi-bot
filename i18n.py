import json
import os
import re
from typing import Any, Dict, Optional, Tuple

DEFAULT_LANG = "it"
NON_IT_FALLBACK_LANG = "en"
_PREFERRED_ORDER = ("it", "en")
_LOCALES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")

_ROMAN_TITLE_RE = re.compile(
    r"\b(Ii|Iii|Iv|Vi|Vii|Viii|Ix|Xi|Xii|Xiii|Xiv|Xv|Xvi|Xvii|Xviii|Xix|Xx)\b"
)

_ROOM_TYPE_KEY_MAP: Dict[str, str] = {
    "aula didattica": "aula.type_classroom",
    "sala": "aula.type_hall",
    "studio": "aula.type_study",
}


def load_translations(locales_dir: str = _LOCALES_DIR) -> Dict[str, Dict[str, str]]:
    """Carica tutti i cataloghi JSON da locales/ validando la struttura chiave -> stringa."""
    loaded: Dict[str, Dict[str, str]] = {}
    if not os.path.isdir(locales_dir):
        return loaded

    for fname in sorted(os.listdir(locales_dir)):
        if not fname.endswith(".json"):
            continue
        lang_code = os.path.splitext(fname)[0].strip().lower()
        if not lang_code:
            continue
        fpath = os.path.join(locales_dir, fname)
        with open(fpath, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            loaded[lang_code] = {str(k): str(v) for k, v in raw.items()}

    ordered: Dict[str, Dict[str, str]] = {}
    for code in _PREFERRED_ORDER:
        if code in loaded:
            ordered[code] = loaded[code]
    for code in sorted(loaded):
        if code not in ordered:
            ordered[code] = loaded[code]
    return ordered


TRANSLATIONS: Dict[str, Dict[str, str]] = load_translations()
SUPPORTED_LANGS: Tuple[str, ...] = tuple(TRANSLATIONS.keys()) or (DEFAULT_LANG,)


def normalize_lang_code(candidate: Optional[str]) -> Optional[str]:
    """Normalizza un tag lingua (es. 'en-US' -> 'en'); altre lingue non italiane ricadono su 'en'."""
    if not candidate:
        return None
    code = str(candidate).replace("_", "-").split("-")[0].strip().lower()
    if not code:
        return None
    if code in SUPPORTED_LANGS:
        return code
    if NON_IT_FALLBACK_LANG in SUPPORTED_LANGS:
        return NON_IT_FALLBACK_LANG
    return DEFAULT_LANG


def resolve_lang(
    user_lang_pref: Optional[str] = None,
    telegram_lang_code: Optional[str] = None,
) -> str:
    """Risolve la lingua attiva: preferenza salvata -> Telegram (non-IT -> EN) -> default IT."""
    for candidate in (user_lang_pref, telegram_lang_code):
        norm = normalize_lang_code(candidate)
        if norm:
            return norm
    return DEFAULT_LANG


def get_language_label(lang: str) -> str:
    """Restituisce il nome nativo della lingua (es. 'Italiano', 'English')."""
    lang_norm = resolve_lang(lang)
    return TRANSLATIONS.get(lang_norm, {}).get("meta.language_name", lang_norm.upper())


def t(key: str, lang: str = DEFAULT_LANG, **kwargs: Any) -> str:
    """Traduce una chiave dal catalogo i18n con fallback sicuro sul default."""
    lang_norm = resolve_lang(lang)
    template = (
        TRANSLATIONS.get(lang_norm, {}).get(key)
        or TRANSLATIONS.get(DEFAULT_LANG, {}).get(key)
        or key
    )
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except Exception:
        return template


def smart_title(text: Any, fix_roman: bool = True) -> str:
    """Applica Title Case preservando i numeri romani maiuscoli (es. 'Analisi II', 'Modulo IV')."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    titled = raw.title()
    if not fix_roman:
        return titled
    return _ROMAN_TITLE_RE.sub(lambda m: m.group(1).upper(), titled)


def localize_floor(livello: Any, lang: str = DEFAULT_LANG) -> str:
    """Formatta il livello del piano nella lingua richiesta senza simboli di grado."""
    if livello is None:
        return t("aula.floor_unspecified", lang)
    try:
        level_num = int(livello)
    except (TypeError, ValueError):
        return t("aula.floor_unspecified", lang)
    if level_num == 0:
        return t("aula.floor_ground", lang)
    if level_num == -1:
        return t("aula.floor_basement", lang)
    return t("aula.floor_number", lang, level=level_num)


def localize_room_type(raw_type: Any, lang: str = DEFAULT_LANG) -> str:
    """Localizza la tipologia di spazio (es. 'Sala', 'studio' -> 'Study Room')."""
    cleaned = str(raw_type or "").strip()
    if not cleaned:
        return ""
    key = _ROOM_TYPE_KEY_MAP.get(cleaned.lower())
    if key:
        return t(key, lang)
    return smart_title(cleaned, fix_roman=False)


_EDIFICIO_PREFIX_RE = re.compile(r"^Edificio\b", re.IGNORECASE)


def localize_building_name(raw_name: Any, lang: str = DEFAULT_LANG) -> str:
    """Localizza la parola generica 'Edificio' -> 'Building' in inglese preservando i nomi propri."""
    cleaned = str(raw_name or "").strip()
    if not cleaned:
        return ""
    if resolve_lang(lang) == "en":
        return _EDIFICIO_PREFIX_RE.sub("Building", cleaned, count=1)
    return cleaned


def format_status_text(status_info: Dict[str, Any], lang: str = DEFAULT_LANG) -> str:
    """Formatta lo stato in tempo reale di un'aula nella lingua selezionata."""
    state = status_info.get("state")
    from_time = status_info.get("from_time")
    to_time = status_info.get("to_time")
    if state == "free_until" and to_time:
        return t("aula.status_free_until", lang, time=to_time)
    if state == "occupied_window" and from_time and to_time:
        return t("aula.status_occupied_window", lang, start=from_time, end=to_time)
    if state == "occupied_until" and to_time:
        return t("aula.status_occupied_until", lang, time=to_time)
    if state == "free_from" and from_time:
        return t("aula.status_free_from", lang, time=from_time)
    return t("aula.status_free_all_day", lang)
