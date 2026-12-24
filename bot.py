import ast
import asyncio
import html
import logging
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from telegram import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InlineQueryResultsButton,
    ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import Conflict, NetworkError, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from i18n import (
    DEFAULT_LANG,
    SUPPORTED_LANGS,
    format_status_text,
    get_language_label,
    localize_building_name,
    localize_floor,
    localize_room_type,
    resolve_lang,
    smart_title,
    t,
)

# Configurazione Logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ==============================================================================
# 1. CONFIGURAZIONE CENTRALIZZATA (env vars / Render Secrets)
# ==============================================================================

TELEGRAM_TOKEN = (
    os.environ.get("TELEGRAM_TOKEN")
    or os.environ.get("BOT_TOKEN")
    or ""
).strip()

BOT_SERVICE_NAME = os.environ.get("BOT_SERVICE_NAME", "doveunipibot").strip()
BOT_USERNAME = os.environ.get("BOT_USERNAME", "doveunipibot").lstrip("@").strip()
WELCOME_STICKER_ID = os.environ.get(
    "WELCOME_STICKER_ID",
    "CAACAgQAAxkBAAIsdmrwleejJt4LPp0y_zy_33augvCGAALnHQACrUeIU3yQdcOSIi3TPQQ",
).strip()

# --- Render / Keep-Alive & Healthcheck ---
BOT_RENDER_URL = os.environ.get("BOT_RENDER_URL", "").strip()
KEEPALIVE_INTERVAL_SECONDS = int(os.environ.get("KEEPALIVE_INTERVAL_SECONDS", "600"))
USE_WEBHOOK = os.environ.get("USE_WEBHOOK", "0").strip().lower() in ("1", "true", "yes")

# --- Link & Canali ---
MAP_BASE_URL = os.environ.get("MAP_BASE_URL", "https://unipi.lamappa.org").rstrip("/")
INSTAGRAM_HANDLE = os.environ.get("INSTAGRAM_HANDLE", "unipilamappaorg").lstrip("@").strip()
INSTAGRAM_URL = os.environ.get("INSTAGRAM_URL", f"https://www.instagram.com/{INSTAGRAM_HANDLE}").strip()
GITHUB_REPO_SLUG = os.environ.get("GITHUB_REPO_SLUG", "luxxiu/dove-unipi-bot").strip()
GITHUB_REPO_URL = os.environ.get("GITHUB_REPO_URL", f"https://github.com/{GITHUB_REPO_SLUG}").strip()

# --- Asset Condivisi (xunipibot/core) ---
INLINE_THUMBNAIL_SIZE = int(os.environ.get("INLINE_THUMBNAIL_SIZE", "48"))
ASSETS_BASE_URL = os.environ.get(
    "ASSETS_BASE_URL",
    "https://raw.githubusercontent.com/xunipibot/core",
).rstrip("/")
ASSETS_REF = os.environ.get("ASSETS_REF", "main").strip()
ASSETS_ICONS_VERSION = os.environ.get("ASSETS_ICONS_VERSION", "20261220_v1").strip()
ASSETS_PLACE_ICONS_VERSION = os.environ.get("ASSETS_PLACE_ICONS_VERSION", "20261224_v1").strip()

BOT_SECRET = os.environ.get("BOT_SECRET", "").strip()

# --- Cloudflare Worker (backend D1 condiviso) ---
CLOUDFLARE_WORKER_URL = os.environ.get("CLOUDFLARE_WORKER_URL", "").rstrip("/")
ENABLE_WORKER_API = bool(CLOUDFLARE_WORKER_URL) and os.environ.get("ENABLE_WORKER_API", "1").strip().lower() not in (
    "0",
    "false",
    "no",
)
VENUES_CACHE_TTL_SECONDS = int(os.environ.get("VENUES_CACHE_TTL_SECONDS", "86400"))
UI_CACHE_MAX_SIZE = int(os.environ.get("UI_CACHE_MAX_SIZE", "300"))
SEARCH_CACHE_MAX_SIZE = int(os.environ.get("SEARCH_CACHE_MAX_SIZE", "300"))
USER_LANG_MISS_TTL_SECONDS = int(os.environ.get("USER_LANG_MISS_TTL_SECONDS", "600"))
_USER_SYNC_TTL_SECONDS = int(os.environ.get("USER_SYNC_TTL_SECONDS", "86400"))
_USER_SYNC_RETRY_SECONDS = int(os.environ.get("USER_SYNC_RETRY_SECONDS", "300"))

# --- Cineca UP API ---
CINECA_API_URL = os.environ.get(
    "CINECA_API_URL",
    "https://apache.prod.up.cineca.it/api/Impegni/getImpegniCalendarioPubblico",
).strip()
CINECA_CLIENTE_ID = os.environ.get("CINECA_CLIENTE_ID", "628de8b9b63679f193b87046").strip()
CINECA_CACHE_TTL_SECONDS = int(os.environ.get("CINECA_CACHE_TTL_SECONDS", "300"))
CINECA_CACHE_MAX_SIZE = int(os.environ.get("CINECA_CACHE_MAX_SIZE", "128"))
CINECA_TIMEOUT_SECONDS = float(os.environ.get("CINECA_TIMEOUT_SECONDS", "8.0"))
CINECA_RETRY_DELAYS = (0.0, 0.4)

# --- SBA API (Orari Biblioteche) ---
SBA_API_URL = os.environ.get(
    "SBA_API_URL",
    "https://www.sba.unipi.it/it/opening_hours/instances",
).strip()
SBA_CACHE_TTL_SECONDS = int(os.environ.get("SBA_CACHE_TTL_SECONDS", "300"))
SBA_CACHE_MAX_SIZE = int(os.environ.get("SBA_CACHE_MAX_SIZE", "64"))
SBA_TIMEOUT_SECONDS = float(os.environ.get("SBA_TIMEOUT_SECONDS", "8.0"))
SBA_RETRY_DELAYS = (0.0, 0.4)

SUPPORTED_PLACE_CATEGORIES = frozenset({"biblioteca", "museo", "ufficio"})

# --- HTTP Client & Cache Limits (Render 512MB RAM) ---
HTTP_TIMEOUT_SECONDS = float(os.environ.get("HTTP_TIMEOUT_SECONDS", "6.0"))
HTTP_CONNECT_TIMEOUT_SECONDS = float(os.environ.get("HTTP_CONNECT_TIMEOUT_SECONDS", "3.0"))
HTTP_MAX_CONNECTIONS = int(os.environ.get("HTTP_MAX_CONNECTIONS", "30"))
HTTP_MAX_KEEPALIVE = int(os.environ.get("HTTP_MAX_KEEPALIVE", "15"))
USER_CACHE_MAX_SIZE = int(os.environ.get("USER_CACHE_MAX_SIZE", "800"))

ROME_TZ = ZoneInfo("Europe/Rome")


# ==============================================================================
# 2. INFRASTRUTTURA RUNTIME: HEALTHCHECK HTTP, KEEP-ALIVE, HTTP CLIENT & ASSETS
# ==============================================================================

_KEEPALIVE_FIRST_DELAY_SECONDS = 30
_KEEPALIVE_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
_KEEPALIVE_RETRY_DELAYS = (0, 2, 5)
_LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})

_BOT_POLLING_ACTIVE = False
_LAST_KEEPALIVE_STATUS: Optional[int] = None
_healthcheck_server: Optional[ThreadingHTTPServer] = None
_keepalive_task: Optional[asyncio.Task] = None
_http_client: Optional[httpx.AsyncClient] = None


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class RenderHealthCheckHandler(BaseHTTPRequestHandler):
    """Healthcheck HTTP minimale per port binding e monitoraggio su Render."""

    def _write_health_response(self, head_only: bool = False) -> None:
        status_code = 200 if _BOT_POLLING_ACTIVE else 503
        body = (
            f"OK: {BOT_SERVICE_NAME} is running (last_ping_status={_LAST_KEEPALIVE_STATUS})\n"
            if _BOT_POLLING_ACTIVE
            else f"ERROR: {BOT_SERVICE_NAME} polling not active\n"
        ).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._write_health_response(head_only=False)

    def do_HEAD(self) -> None:
        self._write_health_response(head_only=True)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def start_healthcheck_server() -> None:
    """Avvia il server HTTP di healthcheck in background quando $PORT è impostata."""
    global _healthcheck_server
    if _healthcheck_server is not None:
        return
    port_env = (os.environ.get("PORT") or "").strip()
    if not port_env:
        return
    try:
        port = int(port_env)
        _healthcheck_server = _ReusableThreadingHTTPServer(("0.0.0.0", port), RenderHealthCheckHandler)
        threading.Thread(
            target=_healthcheck_server.serve_forever,
            name="healthcheck-http",
            daemon=True,
        ).start()
        logger.info(f"Healthcheck HTTP attivo su 0.0.0.0:{port}")
    except Exception as e:
        logger.warning(f"Impossibile avviare healthcheck HTTP su porta {port_env}: {e}")


def stop_healthcheck_server() -> None:
    """Chiude in modo pulito il server HTTP di healthcheck."""
    global _healthcheck_server
    srv = _healthcheck_server
    _healthcheck_server = None
    if srv is None:
        return
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass


def resolve_keepalive_url() -> Optional[str]:
    """Risolve l'URL pubblico esterno per il keep-alive (rifiuta localhost/loopback)."""
    raw = (
        os.environ.get("RENDER_EXTERNAL_URL")
        or os.environ.get("BOT_RENDER_URL")
        or os.environ.get("PING_URL")
        or os.environ.get("RENDER_EXTERNAL_HOSTNAME")
        or BOT_RENDER_URL
        or ""
    ).strip()
    if not raw:
        return None
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    host = (urlparse(raw).hostname or "").lower()
    if not host or host in _LOCALHOST_HOSTS:
        return None
    return f"{raw.rstrip('/')}/"


async def ping_keepalive_once(url: Optional[str] = None) -> bool:
    """Esegue un ping HTTP GET verso l'URL pubblico con retry/backoff (zero fallback localhost)."""
    global _LAST_KEEPALIVE_STATUS

    target_url = url or resolve_keepalive_url()
    if not target_url:
        return False

    headers = {"User-Agent": f"{BOT_SERVICE_NAME}-keepalive/1.0"}
    last_err: Optional[str] = None
    attempts_done = 0
    total_attempts = len(_KEEPALIVE_RETRY_DELAYS)

    async with httpx.AsyncClient(
        timeout=_KEEPALIVE_TIMEOUT,
        follow_redirects=True,
        headers=headers,
    ) as client:
        for attempts_done, delay in enumerate(_KEEPALIVE_RETRY_DELAYS, start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                resp = await client.get(target_url)
                _LAST_KEEPALIVE_STATUS = resp.status_code
                if 200 <= resp.status_code < 400:
                    logger.info(f"Keep-alive OK ({target_url}): HTTP {resp.status_code}")
                    return True
                last_err = f"HTTP {resp.status_code}"
                if resp.status_code < 500 and resp.status_code != 429:
                    break
                logger.warning(f"Keep-alive {last_err} ({target_url}, tentativo {attempts_done}/{total_attempts})")
            except httpx.HTTPError as e:
                last_err = str(e)
                logger.warning(f"Keep-alive errore ({target_url}, tentativo {attempts_done}/{total_attempts}): {e}")

    logger.error(f"Keep-alive fallito ({target_url}, tentativi={attempts_done}): {last_err}")
    return False


async def _keepalive_loop(url: str, interval_seconds: int = KEEPALIVE_INTERVAL_SECONDS) -> None:
    """Loop asincrono a cadenza fissa per prevenire lo sleep su Render."""
    await asyncio.sleep(_KEEPALIVE_FIRST_DELAY_SECONDS)
    while _BOT_POLLING_ACTIVE:
        started_at = time.monotonic()
        try:
            await ping_keepalive_once(url)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Errore imprevisto nel keep-alive loop: {e}")
        elapsed = time.monotonic() - started_at
        await asyncio.sleep(max(1.0, interval_seconds - elapsed))


def start_keepalive_task() -> Optional[asyncio.Task]:
    """Avvia il task di keep-alive solo se è configurato un URL pubblico valido."""
    global _keepalive_task
    if _keepalive_task and not _keepalive_task.done():
        return _keepalive_task
    url = resolve_keepalive_url()
    if not url:
        if os.environ.get("PORT"):
            logger.warning(
                "Keep-alive disabilitato: nessun URL pubblico valido configurato "
                "(RENDER_EXTERNAL_URL / BOT_RENDER_URL / PING_URL)."
            )
        return None
    _keepalive_task = asyncio.create_task(_keepalive_loop(url), name="render-keepalive")
    logger.info(f"Keep-alive attivo verso {url} ogni {KEEPALIVE_INTERVAL_SECONDS}s.")
    return _keepalive_task


async def stop_keepalive_task() -> None:
    """Cancella in modo pulito il task di keep-alive allo spegnimento."""
    global _keepalive_task
    task = _keepalive_task
    _keepalive_task = None
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def get_http_client() -> httpx.AsyncClient:
    """Restituisce il client httpx.AsyncClient singleton con connection pooling."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS, connect=HTTP_CONNECT_TIMEOUT_SECONDS),
            limits=httpx.Limits(max_connections=HTTP_MAX_CONNECTIONS, max_keepalive_connections=HTTP_MAX_KEEPALIVE),
        )
    return _http_client


def build_asset_url(rel_path: str, ref: Optional[str] = None, version: Optional[str] = None) -> str:
    """Costruisce l'URL pubblico di un asset condiviso a partire da xunipibot/core."""
    clean_rel = rel_path.lstrip("/")
    chosen_ref = (ref or ASSETS_REF).strip("/")
    url = f"{ASSETS_BASE_URL}/{chosen_ref}/{clean_rel}"
    if version:
        url = f"{url}?v={version}"
    return url


ICONS: Dict[str, str] = {
    "info": build_asset_url("assets/icons/info.png", version=ASSETS_ICONS_VERSION),
    "instagram": build_asset_url("assets/icons/instagram.png", version=ASSETS_ICONS_VERSION),
    "github": build_asset_url("assets/icons/github.png", version=ASSETS_ICONS_VERSION),
    "link": build_asset_url("assets/icons/link.png", version=ASSETS_ICONS_VERSION),
    "green": build_asset_url("assets/icons/green.png", version=ASSETS_ICONS_VERSION),
    "orange": build_asset_url("assets/icons/orange.png", version=ASSETS_ICONS_VERSION),
    "red": build_asset_url("assets/icons/red.png", version=ASSETS_ICONS_VERSION),
    "table": build_asset_url("assets/icons/table.png", version=ASSETS_ICONS_VERSION),
    "default_building": build_asset_url("assets/icons/edifici/default.png", version=ASSETS_ICONS_VERSION),
    "biblioteca": build_asset_url("assets/icons/biblioteca.png", version=ASSETS_PLACE_ICONS_VERSION),
    "museo": build_asset_url("assets/icons/museo.png", version=ASSETS_PLACE_ICONS_VERSION),
    "ufficio": build_asset_url("assets/icons/ufficio.png", version=ASSETS_PLACE_ICONS_VERSION),
    "dipartimento": build_asset_url("assets/icons/dipartimento.png", version=ASSETS_PLACE_ICONS_VERSION),
}

_available_building_icons: Optional[Set[str]] = None


def _get_available_building_icons(data: Optional[Dict[str, Any]] = None) -> Set[str]:
    """Restituisce il set degli ID edificio/polo con icona PNG disponibile in xunipibot/core."""
    global _available_building_icons
    if _available_building_icons is not None:
        return _available_building_icons
    source = data if data is not None else _worker_venues_cache
    if source:
        ids = set(source.get("edifici", {}).keys()) | set(source.get("poli", {}).keys())
        if ids:
            _available_building_icons = ids
            return ids
    return set()


def get_building_icon_url(
    edificio_id: str,
    polo_id: str = "",
    data: Optional[Dict[str, Any]] = None,
) -> str:
    """Restituisce l'URL dell'icona squircle edificio/polo da xunipibot/core con fallback default."""
    available = _get_available_building_icons(data)
    if edificio_id and edificio_id in available:
        return build_asset_url(f"assets/icons/edifici/{edificio_id}.png", version=ASSETS_ICONS_VERSION)
    if polo_id and polo_id in available:
        return build_asset_url(f"assets/icons/edifici/{polo_id}.png", version=ASSETS_ICONS_VERSION)
    return ICONS["default_building"]


def get_place_icon_url(category: str) -> str:
    """Restituisce l'URL dell'icona squircle dedicata alla categoria (biblioteca, museo, ufficio, dipartimento)."""
    cat = (category or "").strip().lower()
    return ICONS.get(cat, ICONS["default_building"])


def _prune_cache(cache_dict: dict, max_size: int) -> None:
    """Limita la dimensione di una cache in RAM eliminando gli elementi più vecchi."""
    if len(cache_dict) < max_size:
        return
    overflow = len(cache_dict) - max_size + 1
    for key in list(cache_dict.keys())[:overflow]:
        cache_dict.pop(key, None)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Tronca una stringa senza superare il limite in byte UTF-8 (sicuro per callback_data <= 64B)."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


_MD_V1_ESCAPE_RE = re.compile(r"([_*`\[\]])")


def _escape_md(text: str) -> str:
    """Escape minimale dei metacaratteri Markdown v1 per rendere sicuri i fallback testuali."""
    return _MD_V1_ESCAPE_RE.sub(r"\\\1", str(text))


def _format_activity_name(raw_name: Any, fallback: str) -> str:
    """Normalizza il nome dell'attività didattica preservando numeri romani e sigle miste."""
    cleaned = str(raw_name or "").strip()
    if not cleaned:
        return fallback
    if cleaned.isupper():
        return smart_title(cleaned, fix_roman=True)
    return cleaned


def _format_lecturer_list(docenti: list, lang: str = DEFAULT_LANG) -> str:
    """Formatta l'elenco dei docenti con iniziale puntato e smart_title."""
    formatted: List[str] = []
    for d in docenti or []:
        if not isinstance(d, dict):
            continue
        nome = smart_title(d.get("nome"), fix_roman=False)
        cognome = smart_title(d.get("cognome"), fix_roman=False)
        if not nome and not cognome:
            continue
        formatted.append(f"{nome[0]}. {cognome}" if nome else cognome)
    return ", ".join(formatted) if formatted else t("common.dash", lang)


# ==============================================================================
# 3. DATA & API CLIENT (SOLO CLOUDFLARE WORKER D1 + CACHE RAM + CINECA UP)
# ==============================================================================

_EMPTY_AULE_DATA: Dict[str, Any] = {
    "pois": [],
    "piani": {},
    "edifici": {},
    "poli": {},
    "places": [],
    "departments": [],
}
_worker_venues_cache: Optional[Dict[str, Any]] = None
_worker_venues_etag: Optional[str] = None
_worker_venues_ts: float = 0.0
_DATA_VERSION: int = 0
_UI_CACHE: Dict[Tuple[Any, ...], Any] = {}
_SEARCH_CACHE: Dict[Tuple[int, str], list] = {}
_ENTITY_SEARCH_CACHE: Dict[Tuple[int, str, str], list] = {}
_cineca_cache: Dict[Tuple[str, str], Tuple[float, list]] = {}
_sba_cache: Dict[Tuple[str, str, str], Tuple[float, list]] = {}
_USER_LANG: Dict[int, str] = {}
_USER_LANG_MISS_TS: Dict[int, float] = {}
_SYNCED_USERS_TS: Dict[int, float] = {}
_BG_TASKS: Set[asyncio.Task] = set()

_CINECA_LINK_RE = re.compile(r"linkCalendarioId=([a-zA-Z0-9]+)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def invalidate_data_caches() -> None:
    """Invalida tutte le cache derivate (UI, ricerca, icone) quando cambia la versione dati D1."""
    global _available_building_icons
    _UI_CACHE.clear()
    _SEARCH_CACHE.clear()
    _ENTITY_SEARCH_CACHE.clear()
    _available_building_icons = None


def _ui_cache_get(key: Tuple[Any, ...]) -> Optional[Any]:
    return _UI_CACHE.get(key)


def _ui_cache_set(key: Tuple[Any, ...], value: Any) -> Any:
    _prune_cache(_UI_CACHE, UI_CACHE_MAX_SIZE)
    _UI_CACHE[key] = value
    return value


def get_worker_headers() -> Dict[str, str]:
    """Genera gli header di autenticazione riservati a dove-unipi-bot."""
    secret = (BOT_SECRET or "").strip()
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
        headers["X-Bot-Secret"] = secret
    return headers


def _snapshot_to_aule_data(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Converte lo snapshot canonico di dove-unipi-worker nella struttura usata dal bot."""
    poli: Dict[str, Any] = {}
    for p in snapshot.get("poles") or []:
        pid = p.get("polo_id")
        if not pid:
            continue
        links = dict(p.get("links") or {})
        if p.get("google_maps_url"):
            links["google_maps"] = p["google_maps_url"]
        if p.get("apple_maps_url"):
            links["apple_maps"] = p["apple_maps_url"]
        if p.get("cineca_url"):
            links["cineca"] = p["cineca_url"]
        poli[pid] = {
            "nome": p.get("nome") or "",
            "type": p.get("type") or "",
            "alias": p.get("aliases") or [],
            "id_database": p.get("id_database") or "",
            "data": {"indirizzo": p.get("indirizzo") or ""},
            "contacts": p.get("contacts") or {},
            "links": links,
            "lat": p.get("lat"),
            "lon": p.get("lon"),
            "note": p.get("note") or "",
        }

    edifici: Dict[str, Any] = {}
    for b in snapshot.get("buildings") or []:
        eid = b.get("edificio_id")
        if not eid:
            continue
        edifici[eid] = {
            "polo_id": b.get("polo_id") or "",
            "codice": b.get("codice") or "",
            "nome": b.get("nome") or "",
            "via": b.get("via") or "",
            "numero_civico": b.get("numero_civico") or "",
            "comune": b.get("comune") or "Pisa",
            "links": b.get("links") or {},
        }

    piani: Dict[str, Any] = {}
    for fl in snapshot.get("floors") or []:
        fl_id = fl.get("piano_id")
        if not fl_id:
            continue
        piani[fl_id] = {
            "edificio_id": fl.get("edificio_id") or "",
            "livello": fl.get("livello"),
            "file_planimetria": fl.get("file_planimetria") or "",
            "links": fl.get("links") or {},
        }

    pois: List[Dict[str, Any]] = []
    for c in snapshot.get("classrooms") or []:
        aid = c.get("aula_id")
        if not aid:
            continue
        pois.append({
            "id": aid,
            "codice": c.get("codice") or "",
            "nome": c.get("nome") or "",
            "tipo": c.get("tipo") or "",
            "piano_id": c.get("piano_id") or "",
            "capienza": c.get("capienza"),
            "alias": c.get("aliases") or [],
            "servizi": c.get("servizi") or [],
            "coords": c.get("coords") or {},
            "links": c.get("links") or {},
        })

    places: List[Dict[str, Any]] = []
    for pl in snapshot.get("places") or []:
        pl_id = pl.get("place_id")
        cat = (pl.get("category") or "").strip().lower()
        if not pl_id or cat not in SUPPORTED_PLACE_CATEGORIES:
            continue
        links = dict(pl.get("links") or {})
        if pl.get("google_maps_url"):
            links["google_maps"] = pl["google_maps_url"]
        if pl.get("apple_maps_url"):
            links["apple_maps"] = pl["apple_maps_url"]
        places.append({
            "id": str(pl_id),
            "category": cat,
            "nome": pl.get("nome") or "",
            "alias": pl.get("aliases") or [],
            "indirizzo": pl.get("indirizzo") or "",
            "website_url": pl.get("website_url") or "",
            "google_maps_url": pl.get("google_maps_url") or links.get("google_maps") or "",
            "links": links,
            "metadata": pl.get("metadata") or {},
            "note": pl.get("note") or "",
        })

    departments: List[Dict[str, Any]] = []
    for d in snapshot.get("departments") or []:
        did = d.get("dipartimento_id")
        if not did:
            continue
        links = dict(d.get("links") or {})
        if d.get("google_maps_url"):
            links["google_maps"] = d["google_maps_url"]
        departments.append({
            "id": str(did),
            "category": "dipartimento",
            "nome": d.get("nome") or "",
            "alias": [d["dip_esami_code"]] if d.get("dip_esami_code") else [],
            "indirizzo": d.get("indirizzo") or "",
            "website_url": d.get("website_url") or d.get("unipi_url") or "",
            "google_maps_url": d.get("google_maps_url") or links.get("google_maps") or "",
            "links": links,
            "metadata": {},
            "note": d.get("note") or "",
        })

    return {
        "poli": poli,
        "edifici": edifici,
        "piani": piani,
        "pois": pois,
        "places": places,
        "departments": departments,
    }


async def refresh_venues_from_worker(force: bool = False) -> bool:
    """Aggiorna la cache dei luoghi/aule dal Cloudflare Worker usando BOT_SECRET ed ETag (TTL 24h)."""
    global _worker_venues_cache, _worker_venues_etag, _worker_venues_ts, _DATA_VERSION
    if not ENABLE_WORKER_API or not (BOT_SECRET or "").strip():
        return False
    now_mono = time.monotonic()
    if (
        not force
        and _worker_venues_cache is not None
        and (now_mono - _worker_venues_ts) < VENUES_CACHE_TTL_SECONDS
    ):
        return True

    headers = get_worker_headers()
    if _worker_venues_etag and not force:
        headers["If-None-Match"] = _worker_venues_etag
    try:
        client = get_http_client()
        resp = await client.get(
            f"{CLOUDFLARE_WORKER_URL}/api/venues/snapshot",
            params={"scope": "full"},
            headers=headers,
            timeout=10.0,
        )
        if resp.status_code == 304 and _worker_venues_cache is not None:
            _worker_venues_ts = now_mono
            return True
        if resp.status_code == 200:
            payload = resp.json()
            if payload.get("ok"):
                _worker_venues_cache = _snapshot_to_aule_data(payload)
                _worker_venues_etag = resp.headers.get("ETag")
                _worker_venues_ts = now_mono
                _DATA_VERSION += 1
                invalidate_data_caches()
                logger.info(
                    f"Caricati dati dal Worker D1 v{_DATA_VERSION} "
                    f"(POIs: {len(_worker_venues_cache['pois'])}, poli: {len(_worker_venues_cache['poli'])}, "
                    f"luoghi: {len(_worker_venues_cache['places'])}, dip.: {len(_worker_venues_cache['departments'])})"
                )
                return True
        logger.warning(f"Refresh snapshot Worker fallito: HTTP {resp.status_code}")
    except Exception as e:
        logger.warning(f"Errore refresh snapshot dal Worker: {e}")
    return False


def now_rome() -> datetime:
    """Restituisce la data/ora corrente nel fuso orario Europe/Rome."""
    return datetime.now(ROME_TZ)


def load_aule_data() -> Dict[str, Any]:
    """Restituisce i dati aule cachati in RAM dal Cloudflare Worker D1 (zero file locali)."""
    if _worker_venues_cache is not None:
        return _worker_venues_cache
    return _EMPTY_AULE_DATA


async def get_user_lang(
    telegram_id: int,
    telegram_lang_code: Optional[str] = None,
) -> str:
    """Risolve la lingua utente (gruppi sempre in italiano) da cache o Cloudflare D1."""
    if telegram_id < 0:
        return DEFAULT_LANG
    if telegram_id in _USER_LANG:
        return _USER_LANG[telegram_id]
    fallback = resolve_lang(None, telegram_lang_code)
    now_mono = time.monotonic()
    miss_ts = _USER_LANG_MISS_TS.get(telegram_id)
    if miss_ts and (now_mono - miss_ts) < USER_LANG_MISS_TTL_SECONDS:
        return fallback
    if ENABLE_WORKER_API and (BOT_SECRET or "").strip():
        try:
            client = get_http_client()
            resp = await client.get(
                f"{CLOUDFLARE_WORKER_URL}/api/user/settings",
                params={"telegram_id": str(telegram_id)},
                headers=get_worker_headers(),
                timeout=2.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("ok") and data.get("has_profile") and data.get("lang"):
                    resolved = resolve_lang(data.get("lang"), telegram_lang_code)
                    _prune_cache(_USER_LANG, USER_CACHE_MAX_SIZE)
                    _USER_LANG[telegram_id] = resolved
                    _USER_LANG_MISS_TS.pop(telegram_id, None)
                    return resolved
            _prune_cache(_USER_LANG_MISS_TS, USER_CACHE_MAX_SIZE)
            _USER_LANG_MISS_TS[telegram_id] = now_mono
        except Exception as e:
            _prune_cache(_USER_LANG_MISS_TS, USER_CACHE_MAX_SIZE)
            _USER_LANG_MISS_TS[telegram_id] = now_mono
            logger.debug(f"Lettura lingua utente {telegram_id} fallita: {e}")
    return fallback


async def sync_user_profile_to_worker(
    telegram_id: int,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    lang: Optional[str] = None,
    detected_lang: Optional[str] = None,
) -> Tuple[bool, str]:
    """Sincronizza in modo non distruttivo profilo/lingua su D1 (detected_lang vs lang)."""
    fallback = resolve_lang(lang or _USER_LANG.get(telegram_id), detected_lang)
    if telegram_id < 0:
        return False, DEFAULT_LANG
    if lang:
        _prune_cache(_USER_LANG, USER_CACHE_MAX_SIZE)
        _USER_LANG[telegram_id] = resolve_lang(lang)
        _USER_LANG_MISS_TS.pop(telegram_id, None)
    if not ENABLE_WORKER_API or not (BOT_SECRET or "").strip():
        return False, fallback

    payload: Dict[str, Any] = {
        "telegram_id": telegram_id,
        "username": username,
        "first_name": first_name,
    }
    if lang:
        payload["lang"] = resolve_lang(lang)
    if detected_lang:
        payload["detected_lang"] = resolve_lang(detected_lang)

    try:
        client = get_http_client()
        resp = await client.post(
            f"{CLOUDFLARE_WORKER_URL}/api/user/settings",
            json=payload,
            headers=get_worker_headers(),
            timeout=3.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            resolved = resolve_lang(data.get("lang"), lang or detected_lang)
            _prune_cache(_USER_LANG, USER_CACHE_MAX_SIZE)
            _USER_LANG[telegram_id] = resolved
            _USER_LANG_MISS_TS.pop(telegram_id, None)
            _prune_cache(_SYNCED_USERS_TS, USER_CACHE_MAX_SIZE)
            _SYNCED_USERS_TS[telegram_id] = time.monotonic()
            return True, resolved
        logger.warning(f"Sync profilo utente {telegram_id} fallito: HTTP {resp.status_code}")
    except Exception as e:
        logger.warning(f"Sync profilo utente {telegram_id} errore: {e}")
    return False, fallback


def schedule_user_sync(user: Any) -> bool:
    """Registra/aggiorna in background qualsiasi utente che interagisce col bot (max 1 sync ogni 24h)."""
    if not ENABLE_WORKER_API or user is None:
        return False
    if getattr(user, "is_bot", False):
        return False
    user_id = getattr(user, "id", None)
    if not isinstance(user_id, int) or user_id <= 0:
        return False

    now_mono = time.monotonic()
    last_ts = _SYNCED_USERS_TS.get(user_id)
    if last_ts is not None and (now_mono - last_ts) < _USER_SYNC_TTL_SECONDS:
        return False

    _prune_cache(_SYNCED_USERS_TS, USER_CACHE_MAX_SIZE)
    _SYNCED_USERS_TS[user_id] = now_mono

    detected = resolve_lang(None, getattr(user, "language_code", None))
    username = getattr(user, "username", None)
    first_name = getattr(user, "first_name", None)

    async def _run_sync() -> None:
        ok, _ = await sync_user_profile_to_worker(
            telegram_id=user_id,
            username=username,
            first_name=first_name,
            detected_lang=detected,
        )
        if not ok:
            _SYNCED_USERS_TS[user_id] = time.monotonic() - _USER_SYNC_TTL_SECONDS + _USER_SYNC_RETRY_SECONDS

    task = asyncio.create_task(_run_sync(), name=f"sync-user-{user_id}")
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return True


async def track_any_user_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Intercetta ogni update (comandi, bottoni, inline, menzioni) per registrare tutti gli utenti."""
    user = update.effective_user
    if user:
        schedule_user_sync(user)


def is_same_polo_edificio(polo_name: str, edificio_name: str) -> bool:
    """Verifica se edificio e polo hanno lo stesso nome sostanziale."""
    if not edificio_name or not polo_name:
        return True
    p1 = polo_name.strip().lower()
    e1 = edificio_name.strip().lower()
    if p1 == e1:
        return True

    def clean(s: str) -> str:
        for prefix in ("polo ", "complesso ", "palazzo "):
            if s.startswith(prefix):
                s = s[len(prefix):]
        return s.strip()

    return clean(p1) == clean(e1)


def build_percorso(
    poi: dict,
    piano: dict,
    edificio: dict,
    polo: dict,
    lang: str = DEFAULT_LANG,
) -> str:
    """Costruisce il percorso: Polo › Edificio › Piano › Aula (omette edificio se coincide col polo)."""
    polo_name = (polo.get("nome") or "UniPi").strip()
    edificio_name = (edificio.get("nome") or "").strip()
    piano_str = localize_floor(piano.get("livello"), lang=lang)
    aula_name = (poi.get("codice") or poi.get("nome") or t("common.default_room", lang)).strip()

    parts: List[str] = []
    if polo_name:
        parts.append(polo_name)
    if edificio_name and not is_same_polo_edificio(polo_name, edificio_name):
        parts.append(localize_building_name(edificio_name, lang=lang))
    if piano_str:
        parts.append(piano_str)
    if aula_name:
        parts.append(aula_name)

    return " › ".join(parts)


def extract_cineca_link_id(polo: dict, polo_id: str) -> Optional[str]:
    """Estrae l'id del calendario Cineca (24 caratteri hex) per il polo specificato."""
    if polo_id == "6501c860675557007eb417c0CUR":
        return "6501c860675557007eb417c0"
    cineca_link = polo.get("links", {}).get("cineca", "")
    match = _CINECA_LINK_RE.search(cineca_link)
    if match:
        return match.group(1)[:24]
    return None


async def fetch_cineca_events(cal_id: str, date_str: str) -> list:
    """Chiamata async POST a Cineca UP tramite httpx singleton con cache limitata e retry."""
    cache_key = (cal_id, date_str)
    now_ts = time.monotonic()
    cached = _cineca_cache.get(cache_key)
    if cached and (now_ts - cached[0]) < CINECA_CACHE_TTL_SECONDS:
        return cached[1]

    payload = {
        "mostraImpegniAnnullati": True,
        "mostraIndisponibilitaTotali": False,
        "linkCalendarioId": cal_id,
        "clienteId": CINECA_CLIENTE_ID,
        "pianificazioneTemplate": False,
        "dataInizio": f"{date_str}T00:00:00",
        "dataFine": f"{date_str}T23:59:59",
    }
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"{BOT_SERVICE_NAME}/1.0",
    }

    client = get_http_client()
    for attempt, delay in enumerate(CINECA_RETRY_DELAYS):
        if delay:
            await asyncio.sleep(delay)
        try:
            resp = await client.post(
                CINECA_API_URL,
                json=payload,
                headers=headers,
                timeout=CINECA_TIMEOUT_SECONDS,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    _prune_cache(_cineca_cache, CINECA_CACHE_MAX_SIZE)
                    _cineca_cache[cache_key] = (now_ts, data)
                    return data
            if 400 <= resp.status_code < 500 and resp.status_code != 429:
                logger.warning(f"Chiamata Cineca UP rifiutata ({resp.status_code}) per cal_id={cal_id}")
                break
            logger.warning(
                f"Chiamata Cineca UP HTTP {resp.status_code} per cal_id={cal_id} (tentativo {attempt + 1})"
            )
        except Exception as e:
            if attempt == len(CINECA_RETRY_DELAYS) - 1:
                logger.warning(f"Chiamata Cineca UP fallita per cal_id={cal_id}: {e}")

    if cached:
        return cached[1]
    return []


async def get_polo_events_today(polo_id: str, now_dt: datetime) -> list:
    """Recupera in modo non bloccante gli eventi della giornata per il polo specificato."""
    if ENABLE_WORKER_API:
        await refresh_venues_from_worker(force=False)
    data = load_aule_data()
    polo = data.get("poli", {}).get(polo_id, {})
    cal_id = extract_cineca_link_id(polo, polo_id)
    if not cal_id:
        return []
    return await fetch_cineca_events(cal_id, now_dt.strftime("%Y-%m-%d"))


def format_place_address(raw_address: Any, lang: str = DEFAULT_LANG) -> str:
    """Normalizza l'indirizzo di un luogo/dipartimento (gestisce anche liste serializzate)."""
    if isinstance(raw_address, (list, tuple)):
        parts = [str(x).strip() for x in raw_address if str(x).strip()]
        return " / ".join(parts) if parts else t("place.address_unavailable", lang)
    cleaned = str(raw_address or "").strip()
    if not cleaned:
        return t("place.address_unavailable", lang)
    if cleaned.startswith("[") and cleaned.endswith("]"):
        try:
            parsed = ast.literal_eval(cleaned)
            if isinstance(parsed, (list, tuple)):
                parts = [str(x).strip() for x in parsed if str(x).strip()]
                if parts:
                    return " / ".join(parts)
        except (ValueError, SyntaxError):
            pass
    return cleaned


def get_week_bounds(dt: datetime) -> Tuple[date, date]:
    """Restituisce (lunedì, domenica) della settimana contenente la data indicata."""
    target = dt.date()
    monday = target - timedelta(days=target.weekday())
    sunday = monday + timedelta(days=6)
    return monday, sunday


def extract_library_nid(place: dict) -> Optional[str]:
    """Estrae il Node ID (nid) SBA della biblioteca da metadata.nid o place_id numerico."""
    meta = place.get("metadata") or {}
    nid = str(meta.get("nid") or "").strip()
    if nid.isdigit():
        return nid
    pid = str(place.get("id") or "").strip()
    if pid.isdigit():
        return pid
    return None


def _normalize_hhmm(raw_time: Any) -> Optional[str]:
    """Converte '09:00' o '09:00:00' in formato canonico 'HH:MM'."""
    val = str(raw_time or "").strip()
    if len(val) >= 5 and val[2] == ":" and val[:2].isdigit() and val[3:5].isdigit():
        return val[:5]
    return None


def _merge_time_intervals(intervals: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Ordina e unisce intervalli orari ('HH:MM', 'HH:MM') contigui o sovrapposti."""
    if not intervals:
        return []
    ordered = sorted(set(intervals))
    merged: List[Tuple[str, str]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def _strip_notice_text(raw_notice: Any) -> str:
    """Pulisce eventuali tag/entità HTML negli avvisi dell'API SBA."""
    text = html.unescape(str(raw_notice or ""))
    text = _HTML_TAG_RE.sub(" ", text)
    return " ".join(text.split()).strip()


def _weekday_short(day_obj: date, lang: str = DEFAULT_LANG) -> str:
    keys = (
        "place.weekday_mon",
        "place.weekday_tue",
        "place.weekday_wed",
        "place.weekday_thu",
        "place.weekday_fri",
        "place.weekday_sat",
        "place.weekday_sun",
    )
    return t(keys[day_obj.weekday()], lang)


def _compute_library_today_status(
    today_intervals: List[Tuple[str, str]],
    now_dt: datetime,
    lang: str = DEFAULT_LANG,
) -> str:
    """Calcola lo stato aperto/chiuso odierno della biblioteca dagli intervalli SBA del giorno."""
    if not today_intervals:
        return t("place.hours_closed_today", lang)
    now_hhmm = now_dt.strftime("%H:%M")
    for start, end in today_intervals:
        if start <= now_hhmm < end:
            return t("place.hours_open_until", lang, time=end)
    for start, _ in today_intervals:
        if start > now_hhmm:
            return t("place.hours_opens_at", lang, time=start)
    return t("place.hours_closed_today", lang)


async def fetch_sba_opening_hours(nid: str, from_date: str, to_date: str) -> Optional[list]:
    """Interroga l'API pubblica SBA per gli orari di una biblioteca con cache limitata e retry."""
    cache_key = (str(nid), from_date, to_date)
    now_ts = time.monotonic()
    cached = _sba_cache.get(cache_key)
    if cached and (now_ts - cached[0]) < SBA_CACHE_TTL_SECONDS:
        return cached[1]

    params = {"nid": str(nid), "from_date": from_date, "to_date": to_date}
    headers = {"User-Agent": f"{BOT_SERVICE_NAME}/1.0", "Accept": "application/json"}
    client = get_http_client()
    for attempt, delay in enumerate(SBA_RETRY_DELAYS):
        if delay:
            await asyncio.sleep(delay)
        try:
            resp = await client.get(
                SBA_API_URL,
                params=params,
                headers=headers,
                timeout=SBA_TIMEOUT_SECONDS,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    _prune_cache(_sba_cache, SBA_CACHE_MAX_SIZE)
                    _sba_cache[cache_key] = (now_ts, data)
                    return data
            if 400 <= resp.status_code < 500 and resp.status_code != 429:
                logger.warning(f"Chiamata SBA rifiutata ({resp.status_code}) per nid={nid}")
                break
            logger.warning(
                f"Chiamata SBA HTTP {resp.status_code} per nid={nid} (tentativo {attempt + 1})"
            )
        except Exception as e:
            if attempt == len(SBA_RETRY_DELAYS) - 1:
                logger.warning(f"Chiamata SBA fallita per nid={nid}: {e}")

    if cached:
        return cached[1]
    return None


def build_library_weekly_hours_info(
    instances: Optional[list],
    now_dt: datetime,
    lang: str = DEFAULT_LANG,
) -> Dict[str, Any]:
    """Trasforma le istanze SBA della settimana in tabella DD/MM + stato giornaliero."""
    lang_norm = resolve_lang(lang)
    monday, sunday = get_week_bounds(now_dt)

    if instances is None:
        return {
            "status_text": t("place.hours_error", lang_norm),
            "table_cells": None,
            "rows_list": [],
            "notices": [],
            "error": True,
        }

    by_date: Dict[str, List[Tuple[str, str]]] = {}
    notices: List[str] = []
    seen_notices: Set[str] = set()

    for ev in instances:
        if not isinstance(ev, dict):
            continue
        date_str = str(ev.get("date") or "").strip()[:10]
        if not date_str:
            continue
        start_hhmm = _normalize_hhmm(ev.get("start_time"))
        end_hhmm = _normalize_hhmm(ev.get("end_time"))
        if start_hhmm and end_hhmm:
            by_date.setdefault(date_str, []).append((start_hhmm, end_hhmm))
        notice = _strip_notice_text(ev.get("notice"))
        if notice:
            try:
                day_lbl = date.fromisoformat(date_str).strftime("%d/%m")
                note_entry = f"{day_lbl}: {notice}"
            except ValueError:
                note_entry = notice
            if note_entry not in seen_notices:
                seen_notices.add(note_entry)
                notices.append(note_entry)

    week_days = [monday + timedelta(days=i) for i in range(7)]
    today_str = now_dt.date().isoformat()
    today_intervals = _merge_time_intervals(by_date.get(today_str, []))
    closed_label = t("place.closed", lang_norm)

    if not any(by_date.get(d.isoformat()) for d in week_days):
        status_text = t("place.hours_empty", lang_norm)
    else:
        status_text = _compute_library_today_status(today_intervals, now_dt, lang=lang_norm)

    table_cells: list = [
        [
            {"text": t("common.col_date", lang_norm), "is_header": True, "align": "center"},
            {"text": t("common.col_hours", lang_norm), "is_header": True, "align": "center"},
        ]
    ]
    rows_list: List[Dict[str, str]] = []
    for d_obj in week_days:
        day_iso = d_obj.isoformat()
        is_today = day_iso == today_str
        merged = _merge_time_intervals(by_date.get(day_iso, []))
        hours_str = ", ".join(f"{s} – {e}" for s, e in merged) if merged else closed_label
        date_cell = f"{_weekday_short(d_obj, lang_norm)} {d_obj.strftime('%d/%m')}"
        table_cells.append([
            {"text": {"type": "bold", "text": date_cell} if is_today else date_cell, "align": "center"},
            {"text": {"type": "bold", "text": hours_str} if is_today else hours_str, "align": "center"},
        ])
        rows_list.append({"date": date_cell, "hours": hours_str})

    return {
        "status_text": status_text,
        "table_cells": table_cells,
        "rows_list": rows_list,
        "notices": notices,
        "error": False,
    }


def _event_matches_aula(ev: dict, aula_id: str, codice_clean: str) -> bool:
    for a in ev.get("aule", []):
        aid = a.get("id")
        acod = (a.get("codice") or "").strip().upper()
        if aid == aula_id or (codice_clean and acod == codice_clean):
            return True
    return False


def compute_aula_status(
    aula_id: str,
    aula_codice: str,
    events: list,
    now_dt: datetime,
    lang: str = DEFAULT_LANG,
) -> Dict[str, Any]:
    """Calcola lo stato in tempo reale di un'aula tramite Interval Merging."""
    codice_clean = (aula_codice or "").strip().upper()
    parsed: List[Dict[str, datetime]] = []

    for ev in events:
        if not _event_matches_aula(ev, aula_id, codice_clean):
            continue
        try:
            s_utc = datetime.fromisoformat(ev["dataInizio"].replace("Z", "+00:00"))
            e_utc = datetime.fromisoformat(ev["dataFine"].replace("Z", "+00:00"))
            s_loc = s_utc.astimezone(ROME_TZ)
            e_loc = e_utc.astimezone(ROME_TZ)
            if s_loc.date() == now_dt.date():
                parsed.append({"start": s_loc, "end": e_loc})
        except Exception:
            continue

    def _pack(is_free: bool, state: str, from_time: Optional[str] = None, to_time: Optional[str] = None) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "is_free": is_free,
            "state": state,
            "from_time": from_time,
            "to_time": to_time,
            "fino": to_time if is_free else (from_time or to_time),
        }
        info["status_text"] = format_status_text(info, lang=lang)
        return info

    if not parsed:
        return _pack(True, "free_all_day")

    parsed.sort(key=lambda x: x["start"])

    # Interval Merging: unione intervalli contigui o sovrapposti
    merged: List[Dict[str, datetime]] = []
    for it in parsed:
        if not merged:
            merged.append({"start": it["start"], "end": it["end"]})
        else:
            last = merged[-1]
            if it["start"] <= last["end"]:
                if it["end"] > last["end"]:
                    last["end"] = it["end"]
            else:
                merged.append({"start": it["start"], "end": it["end"]})

    current_idx: Optional[int] = None
    for idx, it in enumerate(merged):
        if it["start"] <= now_dt < it["end"]:
            current_idx = idx
            break

    if current_idx is not None:
        curr = merged[current_idx]
        free_start_str = curr["end"].strftime("%H:%M")
        if current_idx + 1 < len(merged):
            next_it = merged[current_idx + 1]
            if curr["end"] < next_it["start"]:
                return _pack(False, "occupied_window", from_time=free_start_str, to_time=next_it["start"].strftime("%H:%M"))
            return _pack(False, "occupied_until", to_time=next_it["end"].strftime("%H:%M"))
        return _pack(False, "free_from", from_time=free_start_str)

    next_it = next((it for it in merged if it["start"] > now_dt), None)
    if next_it:
        return _pack(True, "free_until", to_time=next_it["start"].strftime("%H:%M"))

    return _pack(True, "free_all_day")


def _score_aula(
    query_clean: str,
    tokens: List[str],
    poi: dict,
    edificio: dict,
    polo: dict,
) -> int:
    """Calcola il punteggio di rilevanza di un'aula rispetto alla query normalizzata."""
    codice = (poi.get("codice") or "").strip().lower()
    nome = (poi.get("nome") or "").strip().lower()
    tipo = (poi.get("tipo") or "").strip().lower()
    ed_nome = (edificio.get("nome") or "").strip().lower()
    polo_nome = (polo.get("nome") or "").strip().lower()
    aliases = [a.lower() for a in polo.get("alias", [])] + [a.lower() for a in poi.get("alias", [])]

    searchable_corpus = f"{codice} {nome} {tipo} {ed_nome} {polo_nome} {' '.join(aliases)}"
    if not all(tok in searchable_corpus for tok in tokens):
        return 0

    if codice == query_clean:
        return 130
    if nome == query_clean:
        return 120
    if codice.endswith(f" {query_clean}") or codice.startswith(f"{query_clean} "):
        return 100
    if any(part == query_clean for part in codice.split()):
        return 95
    if query_clean in codice:
        return 80
    if query_clean in nome:
        return 70
    if any(query_clean == a for a in aliases):
        return 65
    if query_clean in polo_nome:
        return 60
    if query_clean in ed_nome:
        return 50
    return 30


def search_aule(query: str, pois: list, piani: dict, edifici: dict, poli: dict) -> list:
    """Esegue una ricerca per rilevanza tra le aule e le sale (con cache in RAM legata a _DATA_VERSION)."""
    query_clean = query.strip().lower()
    tokens = query_clean.split()
    if not tokens:
        return []

    use_cache = pois is (_worker_venues_cache.get("pois") if _worker_venues_cache else None)
    cache_key = (_DATA_VERSION, " ".join(tokens))
    if use_cache and cache_key in _SEARCH_CACHE:
        return _SEARCH_CACHE[cache_key]

    scored_results = []
    for poi in pois:
        piano = piani.get(poi.get("piano_id", ""), {})
        edificio = edifici.get(piano.get("edificio_id", ""), {})
        polo = poli.get(edificio.get("polo_id", ""), {})
        score = _score_aula(query_clean, tokens, poi, edificio, polo)
        if score > 0:
            scored_results.append((score, poi, piano, edificio, polo))

    scored_results.sort(
        key=lambda item: (
            -item[0],
            item[4].get("nome", "").lower(),
            item[1].get("codice", "").lower(),
        )
    )
    results = [item[1:] for item in scored_results]
    if use_cache:
        _prune_cache(_SEARCH_CACHE, SEARCH_CACHE_MAX_SIZE)
        _SEARCH_CACHE[cache_key] = results
    return results


_CATEGORY_SEARCH_TERMS: Dict[str, Tuple[str, ...]] = {
    "biblioteca": ("biblioteca", "biblioteche", "biblio", "library", "libraries", "sba"),
    "museo": ("museo", "musei", "museum", "museums", "sma"),
    "ufficio": ("ufficio", "uffici", "office", "offices"),
    "dipartimento": ("dipartimento", "dipartimenti", "department", "departments", "dip"),
}


def _score_place_entity(query_clean: str, tokens: List[str], entity: dict) -> int:
    """Calcola il punteggio di rilevanza per biblioteca, museo, ufficio o dipartimento."""
    nome = (entity.get("nome") or "").strip().lower()
    indirizzo = format_place_address(entity.get("indirizzo")).lower()
    cat = (entity.get("category") or "").strip().lower()
    aliases = [str(a).strip().lower() for a in (entity.get("alias") or []) if str(a).strip()]
    cat_terms = _CATEGORY_SEARCH_TERMS.get(cat, ())
    corpus = f"{nome} {indirizzo} {cat} {' '.join(cat_terms)} {' '.join(aliases)}"
    if not all(tok in corpus for tok in tokens):
        return 0

    if nome == query_clean:
        return 120
    if any(a == query_clean for a in aliases):
        return 110
    if any(part == query_clean for part in nome.split()):
        return 90
    if query_clean in nome:
        return 85
    if any(query_clean in a for a in aliases):
        return 75
    if any(term.startswith(query_clean) for term in cat_terms) and len(query_clean) >= 3:
        return 72
    if query_clean in indirizzo:
        return 45
    return 30


def search_all_entities(
    query: str,
    data: Dict[str, Any],
    lang: str = DEFAULT_LANG,
) -> List[Tuple[str, Any]]:
    """Ricerca unificata su aule, biblioteche, musei, uffici e dipartimenti."""
    query_clean = query.strip().lower()
    tokens = query_clean.split()
    if not tokens:
        return []

    lang_norm = resolve_lang(lang)
    use_cache = data is _worker_venues_cache
    cache_key = (_DATA_VERSION, " ".join(tokens), lang_norm)
    if use_cache and cache_key in _ENTITY_SEARCH_CACHE:
        return _ENTITY_SEARCH_CACHE[cache_key]

    scored: List[Tuple[int, str, str, Any]] = []
    piani = data.get("piani", {})
    edifici = data.get("edifici", {})
    poli = data.get("poli", {})

    for poi in data.get("pois", []):
        piano = piani.get(poi.get("piano_id", ""), {})
        edificio = edifici.get(piano.get("edificio_id", ""), {})
        polo = poli.get(edificio.get("polo_id", ""), {})
        score = _score_aula(query_clean, tokens, poi, edificio, polo)
        if score > 0:
            sort_key = f"{(polo.get('nome') or '').lower()} {(poi.get('codice') or poi.get('nome') or '').lower()}"
            scored.append((score, sort_key, "aula", (poi, piano, edificio, polo)))

    for entity in list(data.get("places") or []) + list(data.get("departments") or []):
        cat = (entity.get("category") or "").strip().lower()
        if cat not in SUPPORTED_PLACE_CATEGORIES and cat != "dipartimento":
            continue
        score = _score_place_entity(query_clean, tokens, entity)
        if score > 0:
            scored.append((score, (entity.get("nome") or "").lower(), "place", entity))

    scored.sort(key=lambda item: (-item[0], item[1]))
    results = [(item[2], item[3]) for item in scored]
    if use_cache:
        _prune_cache(_ENTITY_SEARCH_CACHE, SEARCH_CACHE_MAX_SIZE)
        _ENTITY_SEARCH_CACHE[cache_key] = results
    return results


# ==============================================================================
# 4. DELIVERY HELPERS (RICH MESSAGES, EFFIMERI, TOPIC FORUM & FALLBACK)
# ==============================================================================

class CustomInputRichMessageContent:
    """Rappresenta InputRichMessageContent per Telegram Bot API 10.x nei risultati inline."""

    def __init__(self, blocks: list):
        self.blocks = blocks

    def to_dict(self, recursive: bool = True) -> Dict[str, Any]:
        return {
            "rich_message": {
                "blocks": self.blocks,
            }
        }


def _get_ephemeral_id(message) -> Optional[Any]:
    eph_id = getattr(message, "ephemeral_message_id", None)
    if eph_id:
        return eph_id
    api_kw = getattr(message, "api_kwargs", {}) or {}
    return api_kw.get("ephemeral_message_id")


def _get_topic_thread_id(message, chat=None) -> Optional[int]:
    """Estrae il message_thread_id del topic nei gruppi forum (escludendo General)."""
    if not message:
        return None
    tid = getattr(message, "message_thread_id", None)
    is_topic = bool(getattr(message, "is_topic_message", False))
    is_forum = bool(getattr(chat, "is_forum", False)) if chat else False
    if is_topic and tid:
        return int(tid)
    if is_forum and tid and int(tid) != 1:
        return int(tid)
    return None


def _rich_blockquote(text: str) -> Dict[str, Any]:
    return {
        "type": "blockquote",
        "blocks": [{"type": "paragraph", "text": text}],
    }


def _rich_list_block(items: List[str]) -> Dict[str, Any]:
    """Rende un elenco puntato come paragraph multi-riga (evita bug di rendering dei blocchi list nei client Telegram)."""
    return {
        "type": "paragraph",
        "text": "\n".join(f"• {item}" for item in items),
    }


def _make_rich_button_blocks(rows: List[List[Dict[str, str]]]) -> List[Dict[str, Any]]:
    return [
        {"type": "buttons", "align": "center", "buttons": row}
        for row in rows
        if row
    ]


def _inline_markup_to_rich_blocks(markup) -> List[Dict[str, Any]]:
    rows = getattr(markup, "inline_keyboard", None)
    if not rows and isinstance(markup, dict):
        rows = markup.get("inline_keyboard")
    if not rows:
        return []
    rich_rows: List[List[Dict[str, str]]] = []
    for row in rows:
        r_btns: List[Dict[str, str]] = []
        for btn in row:
            b_dict = btn.to_dict() if hasattr(btn, "to_dict") else dict(btn)
            text = str(b_dict.get("text") or "")
            if not text:
                continue
            item: Dict[str, str] = {"text": text}
            for k in ("callback_data", "url", "switch_inline_query_current_chat"):
                if k in b_dict and b_dict[k] is not None:
                    item[k] = str(b_dict[k])
                    break
            r_btns.append(item)
        if r_btns:
            rich_rows.append(r_btns)
    return _make_rich_button_blocks(rich_rows)


def _rich_rows_to_inline_markup(rows: List[List[Dict[str, str]]]) -> InlineKeyboardMarkup:
    kb_rows: List[List[InlineKeyboardButton]] = []
    for row in rows:
        if not row:
            continue
        kb_row: List[InlineKeyboardButton] = []
        for b in row:
            kw: Dict[str, Any] = {}
            if "callback_data" in b:
                kw["callback_data"] = b["callback_data"]
            elif "url" in b:
                kw["url"] = b["url"]
            elif "switch_inline_query_current_chat" in b:
                kw["switch_inline_query_current_chat"] = b["switch_inline_query_current_chat"]
            kb_row.append(InlineKeyboardButton(b["text"], **kw))
        kb_rows.append(kb_row)
    return InlineKeyboardMarkup(kb_rows)


def _collapse_rich_buttons(blocks: list) -> Optional[list]:
    btn_blocks = [b for b in blocks if b.get("type") == "buttons"]
    if len(btn_blocks) <= 1:
        return None
    non_btn = [b for b in blocks if b.get("type") != "buttons"]
    all_btns: List[Dict[str, Any]] = []
    for b in btn_blocks:
        all_btns.extend(b.get("buttons") or [])
    if all_btns:
        non_btn.append({"type": "buttons", "align": "center", "buttons": all_btns})
    return non_btn


async def send_rich_message_or_fallback(
    bot,
    chat_id: int,
    blocks: list,
    fallback_text: str,
    fallback_markup=None,
    user_id: Optional[int] = None,
    is_group: bool = False,
    allow_public_group: bool = False,
    message_thread_id: Optional[int] = None,
) -> None:
    """Invia un Rich Message (supportando topic forum e messaggi effimeri) con fallback sicuro."""
    if is_group and not user_id and not allow_public_group:
        logger.warning("Tentativo di invio non effimero in gruppo bloccato (user_id mancante).")
        return

    has_rich_buttons = any(b.get("type") == "buttons" for b in blocks)
    tid = int(message_thread_id) if (message_thread_id and int(message_thread_id) > 1) else None

    def _build_rich_payload(
        b_list: list,
        include_reply_markup: bool = True,
        thread_id: Optional[int] = tid,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "rich_message": {"blocks": b_list},
        }
        if thread_id:
            payload["message_thread_id"] = thread_id
        has_btns = any(b.get("type") == "buttons" for b in b_list)
        if include_reply_markup and not has_btns and fallback_markup:
            payload["reply_markup"] = (
                fallback_markup.to_dict() if hasattr(fallback_markup, "to_dict") else fallback_markup
            )
        if user_id:
            payload["ephemeral_message_parameters"] = {"receiver_user_id": user_id}
        return payload

    async def _try_send_rich(thread_id: Optional[int]) -> Optional[Exception]:
        try:
            await bot._post(
                "sendRichMessage",
                data=_build_rich_payload(blocks, include_reply_markup=True, thread_id=thread_id),
            )
            return None
        except Exception as e:
            last_err: Exception = e
            if not has_rich_buttons and fallback_markup:
                inline_blocks = _inline_markup_to_rich_blocks(fallback_markup)
                if inline_blocks:
                    expanded = list(blocks) + inline_blocks
                    for candidate in (expanded, _collapse_rich_buttons(expanded)):
                        if not candidate:
                            continue
                        try:
                            await bot._post(
                                "sendRichMessage",
                                data=_build_rich_payload(candidate, include_reply_markup=False, thread_id=thread_id),
                            )
                            return None
                        except Exception as e_in:
                            last_err = e_in
            else:
                collapsed = _collapse_rich_buttons(blocks)
                if collapsed:
                    try:
                        await bot._post(
                            "sendRichMessage",
                            data=_build_rich_payload(collapsed, include_reply_markup=False, thread_id=thread_id),
                        )
                        return None
                    except Exception as e_col:
                        last_err = e_col
            return last_err

    last_err = await _try_send_rich(tid)
    if last_err is None:
        return
    if tid and "thread" in str(last_err).lower():
        retry_err = await _try_send_rich(None)
        if retry_err is None:
            return
        last_err = retry_err

    logger.warning(f"sendRichMessage fallito ({last_err}), invio fallback standard.")
    send_kwargs: Dict[str, Any] = {}
    if tid:
        send_kwargs["message_thread_id"] = tid
    if user_id:
        send_kwargs["api_kwargs"] = {
            "ephemeral_message_parameters": {"receiver_user_id": user_id}
        }
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=fallback_text,
            reply_markup=fallback_markup,
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=True,
            **send_kwargs,
        )
    except Exception as e2:
        if tid and "thread" in str(e2).lower():
            send_kwargs.pop("message_thread_id", None)
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=fallback_text,
                    reply_markup=fallback_markup,
                    parse_mode=ParseMode.MARKDOWN,
                    disable_web_page_preview=True,
                    **send_kwargs,
                )
                return
            except Exception as e3:
                e2 = e3
        if is_group and user_id:
            logger.warning(f"Fallback effimero fallito ({e2}), messaggio non inviato nel gruppo.")
        else:
            raise


async def safe_edit_message(
    bot,
    query,
    text: Optional[str] = None,
    rich_blocks: Optional[list] = None,
    reply_markup=None,
    parse_mode=ParseMode.MARKDOWN,
) -> None:
    """Modifica un messaggio Telegram supportando messaggi effimeri nei gruppi, inline o standard."""

    def is_not_modified(err: Exception) -> bool:
        return "message is not modified" in str(err).lower()

    is_group = bool(query.message and query.message.chat.type in ("group", "supergroup"))
    eph_id = _get_ephemeral_id(query.message) if query.message else None
    has_rich_buttons = any(b.get("type") == "buttons" for b in rich_blocks) if rich_blocks else False

    async def _post_rich_edit(endpoint: str, base_payload: Dict[str, Any]) -> None:
        try:
            await bot._post(endpoint, data=base_payload)
        except Exception as err:
            if is_not_modified(err):
                return
            if not has_rich_buttons and reply_markup and rich_blocks is not None:
                inline_blocks = _inline_markup_to_rich_blocks(reply_markup)
                if inline_blocks:
                    expanded = list(rich_blocks) + inline_blocks
                    for candidate in (expanded, _collapse_rich_buttons(expanded)):
                        if not candidate:
                            continue
                        try:
                            retry_p = dict(base_payload)
                            retry_p["rich_message"] = {"blocks": candidate}
                            retry_p["reply_markup"] = {"inline_keyboard": []}
                            await bot._post(endpoint, data=retry_p)
                            return
                        except Exception as e_in:
                            if is_not_modified(e_in):
                                return
            collapsed = _collapse_rich_buttons(rich_blocks or [])
            if collapsed:
                retry_payload = dict(base_payload)
                retry_payload["rich_message"] = {"blocks": collapsed}
                await bot._post(endpoint, data=retry_payload)
                return
            raise

    if rich_blocks is not None:
        if query.inline_message_id:
            try:
                rich_payload: Dict[str, Any] = {
                    "inline_message_id": query.inline_message_id,
                    "rich_message": {"blocks": rich_blocks},
                }
                if has_rich_buttons:
                    rich_payload["reply_markup"] = {"inline_keyboard": []}
                elif reply_markup:
                    rich_payload["reply_markup"] = (
                        reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                    )
                await _post_rich_edit("editMessageText", rich_payload)
                return
            except Exception as e:
                if is_not_modified(e):
                    return
                logger.warning(f"editMessageText rich inline fallito ({e}), tento fallback standard.")
        elif query.message:
            chat_id = query.message.chat_id
            msg_id = query.message.message_id
            if is_group and eph_id:
                eph_payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "receiver_user_id": query.from_user.id,
                    "ephemeral_message_id": eph_id,
                    "rich_message": {"blocks": rich_blocks},
                }
                if has_rich_buttons:
                    eph_payload["reply_markup"] = {"inline_keyboard": []}
                elif reply_markup:
                    eph_payload["reply_markup"] = (
                        reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                    )
                try:
                    await _post_rich_edit("editEphemeralMessageText", eph_payload)
                    return
                except Exception as e:
                    if is_not_modified(e):
                        return
                    logger.warning(f"editEphemeralMessageText rich fallito ({e}), tento fallback effimero testuale.")
                    if text:
                        try:
                            eph_fb_payload: Dict[str, Any] = {
                                "chat_id": chat_id,
                                "receiver_user_id": query.from_user.id,
                                "ephemeral_message_id": eph_id,
                                "text": text,
                                "parse_mode": parse_mode,
                                "disable_web_page_preview": True,
                            }
                            if reply_markup:
                                eph_fb_payload["reply_markup"] = (
                                    reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                                )
                            await bot._post("editEphemeralMessageText", data=eph_fb_payload)
                        except Exception as e_eph:
                            if not is_not_modified(e_eph):
                                logger.warning(f"Fallback editEphemeralMessageText fallito ({e_eph}).")
                    return

            rich_payload = {
                "chat_id": chat_id,
                "message_id": msg_id,
                "rich_message": {"blocks": rich_blocks},
            }
            if has_rich_buttons:
                rich_payload["reply_markup"] = {"inline_keyboard": []}
            elif reply_markup:
                rich_payload["reply_markup"] = (
                    reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                )
            try:
                await _post_rich_edit("editMessageText", rich_payload)
                return
            except Exception as e:
                if is_not_modified(e):
                    return
                logger.warning(f"editMessageText rich fallito ({e}), tento fallback standard.")

    try:
        if query.inline_message_id:
            if text:
                await query.edit_message_text(
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
            elif reply_markup:
                await query.edit_message_reply_markup(reply_markup=reply_markup)
        elif query.message:
            if is_group and eph_id and text:
                try:
                    eph_fb_payload = {
                        "chat_id": query.message.chat_id,
                        "receiver_user_id": query.from_user.id,
                        "ephemeral_message_id": eph_id,
                        "text": text,
                        "parse_mode": parse_mode,
                        "disable_web_page_preview": True,
                    }
                    if reply_markup:
                        eph_fb_payload["reply_markup"] = (
                            reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
                        )
                    await bot._post("editEphemeralMessageText", data=eph_fb_payload)
                    return
                except Exception as e_eph:
                    if is_not_modified(e_eph):
                        return
                    logger.warning(f"Fallback editEphemeralMessageText fallito ({e_eph}).")
                    return
            if text:
                await query.edit_message_text(
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
            elif reply_markup:
                await query.edit_message_reply_markup(reply_markup=reply_markup)
    except Exception as e:
        if not is_not_modified(e):
            logger.warning(f"Fallback edit message fallito: {e}")


# ==============================================================================
# 5. UI BUILDERS (FUNZIONI PURE -> (blocks, fallback_text, fallback_markup))
# ==============================================================================

def _format_aula_header(poi: dict, lang: str = DEFAULT_LANG) -> str:
    codice = (poi.get("codice") or poi.get("nome") or t("common.default_room_upper", lang)).strip()
    cap = poi.get("capienza")
    if cap and cap > 0:
        return t("aula.header_with_seats", lang, code=codice.upper(), count=cap)
    return codice.upper()


def _format_schedule_table_md(events_list: List[Dict[str, str]], lang: str = DEFAULT_LANG) -> str:
    col_time = t("common.col_time", lang)
    col_course = t("common.col_course", lang)
    col_lecturer = t("common.col_lecturer", lang)
    w_time = max(len(col_time), *(len(item["time"]) for item in events_list))
    w_course = max(len(col_course), *(len(item["materia"]) for item in events_list))
    lines = [
        f"{col_time:<{w_time}} | {col_course:<{w_course}} | {col_lecturer}",
        f"{'-' * w_time}-+-{'-' * w_course}-+-{'-' * max(len(col_lecturer), 7)}",
    ]
    for item in events_list:
        lines.append(f"{item['time']:<{w_time}} | {item['materia']:<{w_course}} | {item['docenti']}")
    return "```\n" + "\n".join(lines) + "\n```"


def build_aula_rich_message(
    poi: dict,
    piano: dict,
    edificio: dict,
    polo: dict,
    lang: str = DEFAULT_LANG,
    schedule_info: Optional[Dict[str, Any]] = None,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce la scheda Rich Message e il fallback per un'aula (pura; schede statiche cachate)."""
    lang_norm = resolve_lang(lang)
    aula_id = str(poi.get("id") or "")
    cache_key = ("aula", _DATA_VERSION, aula_id, lang_norm) if (schedule_info is None and aula_id) else None
    if cache_key is not None:
        cached = _ui_cache_get(cache_key)
        if cached is not None:
            return cached

    percorso = build_percorso(poi, piano, edificio, polo, lang=lang_norm)
    header_text = _format_aula_header(poi, lang=lang_norm)

    blocks: list = [
        {"type": "heading", "size": 1, "text": header_text},
        {"type": "paragraph", "text": {"type": "bold", "text": percorso}},
    ]

    fb_lines = [
        f"*{_escape_md(header_text)}*",
        "",
        f"*{_escape_md(percorso)}*",
    ]

    raw_tipo = (poi.get("tipo") or "").strip()
    if raw_tipo and raw_tipo.lower() != "aula didattica":
        tipo_label = localize_room_type(raw_tipo, lang=lang_norm)
        type_line = t("aula.type_line", lang_norm, room_type=tipo_label)
        blocks.append({"type": "paragraph", "text": type_line})
        fb_lines.append(_escape_md(type_line))

    if schedule_info is not None:
        st_text = schedule_info.get("status_text") or t("aula.status_free_all_day", lang_norm)
        blocks.append(_rich_blockquote(st_text))
        fb_lines.extend(["", f"> {st_text}"])

        table_cells = schedule_info.get("table_cells")
        if table_cells:
            blocks.append({"type": "table", "cells": table_cells})

        events_list = schedule_info.get("events_list") or []
        if events_list:
            fb_lines.extend(["", _format_schedule_table_md(events_list, lang=lang_norm)])

    button_label = t("btn.refresh", lang_norm) if schedule_info is not None else t("btn.schedule", lang_norm)
    buttons: List[Dict[str, str]] = [
        {"text": button_label, "callback_data": f"sched|{aula_id}"},
        {"text": t("btn.map", lang_norm), "url": f"{MAP_BASE_URL}/{aula_id}"},
    ]
    gmaps_url = polo.get("links", {}).get("google_maps")
    if gmaps_url:
        buttons.append({"text": t("btn.google_maps", lang_norm), "url": gmaps_url})

    btn_rows = [buttons]
    blocks.extend(_make_rich_button_blocks(btn_rows))
    result = (blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows))
    if cache_key is not None:
        return _ui_cache_set(cache_key, result)
    return result


def build_aula_card_by_id(
    aula_id: str,
    lang: str = DEFAULT_LANG,
) -> Tuple[Optional[list], Optional[str], Optional[InlineKeyboardMarkup]]:
    """Costruisce la scheda dell'aula tramite il suo id univoco."""
    data = load_aule_data()
    pois = data.get("pois", [])
    piani = data.get("piani", {})
    edifici = data.get("edifici", {})
    poli = data.get("poli", {})

    target_poi = next((p for p in pois if p.get("id") == aula_id), None)
    if not target_poi:
        return None, None, None

    piano = piani.get(target_poi.get("piano_id", ""), {})
    edificio = edifici.get(piano.get("edificio_id", ""), {})
    polo = poli.get(edificio.get("polo_id", ""), {})
    return build_aula_rich_message(target_poi, piano, edificio, polo, lang=lang)


async def build_aula_with_schedule(
    aula_id: str,
    lang: str = DEFAULT_LANG,
) -> Tuple[Optional[list], Optional[str], Optional[InlineKeyboardMarkup]]:
    """Recupera gli orari Cineca UP e costruisce la scheda aula aggiornata."""
    lang_norm = resolve_lang(lang)
    if ENABLE_WORKER_API:
        await refresh_venues_from_worker(force=False)
    data = load_aule_data()
    pois = data.get("pois", [])
    piani = data.get("piani", {})
    edifici = data.get("edifici", {})
    poli = data.get("poli", {})

    target_poi = next((p for p in pois if p.get("id") == aula_id), None)
    if not target_poi:
        return None, None, None

    piano = piani.get(target_poi.get("piano_id", ""), {})
    edificio = edifici.get(piano.get("edificio_id", ""), {})
    polo_id = edificio.get("polo_id", "")
    polo = poli.get(polo_id, {})

    now_dt = now_rome()
    events = await get_polo_events_today(polo_id, now_dt)

    codice = (target_poi.get("codice") or target_poi.get("nome") or t("common.default_room_upper", lang_norm)).strip()
    status_info = compute_aula_status(aula_id, codice, events, now_dt, lang=lang_norm)

    codice_clean = codice.upper()
    parsed: List[Dict[str, Any]] = []
    for ev in events:
        if not _event_matches_aula(ev, aula_id, codice_clean):
            continue
        try:
            s_utc = datetime.fromisoformat(ev["dataInizio"].replace("Z", "+00:00"))
            e_utc = datetime.fromisoformat(ev["dataFine"].replace("Z", "+00:00"))
            s_loc = s_utc.astimezone(ROME_TZ)
            e_loc = e_utc.astimezone(ROME_TZ)
            if s_loc.date() == now_dt.date():
                parsed.append({
                    "start": s_loc,
                    "end": e_loc,
                    "nome": _format_activity_name(ev.get("nome"), t("common.default_activity", lang_norm)),
                    "docenti": ev.get("docenti") or [],
                })
        except Exception:
            continue

    parsed.sort(key=lambda x: x["start"])

    table_cells = None
    events_list: List[Dict[str, str]] = []
    if parsed:
        table_cells = [
            [
                {"text": t("common.col_time", lang_norm), "is_header": True, "align": "center"},
                {"text": t("common.col_course", lang_norm), "is_header": True, "align": "left"},
                {"text": t("common.col_lecturer", lang_norm), "is_header": True, "align": "left"},
            ]
        ]
        for item in parsed:
            time_range = f"{item['start'].strftime('%H:%M')} – {item['end'].strftime('%H:%M')}"
            materia = item["nome"]
            docs_str = _format_lecturer_list(item["docenti"], lang=lang_norm)
            table_cells.append([
                {"text": time_range, "align": "center"},
                {"text": materia, "align": "left"},
                {"text": docs_str, "align": "left"},
            ])
            events_list.append({
                "time": time_range,
                "materia": materia,
                "docenti": docs_str,
            })

    schedule_info = {
        "status_text": status_info["status_text"],
        "table_cells": table_cells,
        "events_list": events_list,
    }
    return build_aula_rich_message(
        target_poi,
        piano,
        edificio,
        polo,
        lang=lang_norm,
        schedule_info=schedule_info,
    )


def build_welcome_rich_message(
    is_group: bool = False,
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il Rich Message di benvenuto localizzato (cachato)."""
    lang_norm = DEFAULT_LANG if is_group else resolve_lang(lang)
    cache_key = ("welcome", is_group, lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    intro_text = t("welcome.intro_group" if is_group else "welcome.intro_private", lang_norm)
    map_before = t("welcome.map_before_link", lang_norm)
    map_link = t("welcome.map_link_text", lang_norm)
    map_after = t("welcome.map_after_link", lang_norm)

    commands_items = [
        t("welcome.cmd_start", lang_norm),
        t("welcome.cmd_settings", lang_norm),
        t("welcome.cmd_links", lang_norm),
    ]
    commands_blocks: list = [_rich_list_block(commands_items)]
    if is_group:
        commands_blocks.append({"type": "paragraph", "text": t("welcome.group_commands_note", lang_norm)})

    inline_items = [
        t("welcome.inline_room", lang_norm, bot_username=BOT_USERNAME),
        t("welcome.inline_pole", lang_norm, bot_username=BOT_USERNAME),
    ]

    btn_rows = [
        [{"text": t("btn.search_room", lang_norm), "switch_inline_query_current_chat": ""}],
        [
            {"text": t("btn.map", lang_norm), "url": MAP_BASE_URL},
            {"text": t("btn.follow_ig", lang_norm), "url": INSTAGRAM_URL},
        ],
    ]

    blocks: list = [
        {"type": "heading", "size": 1, "text": t("welcome.title", lang_norm)},
        {"type": "paragraph", "text": intro_text},
        {
            "type": "paragraph",
            "text": [
                map_before,
                {"type": "url", "text": map_link, "url": MAP_BASE_URL},
                map_after,
            ],
        },
        {
            "type": "details",
            "summary": t("welcome.commands_summary", lang_norm),
            "blocks": commands_blocks,
        },
        {
            "type": "details",
            "summary": t("welcome.inline_summary", lang_norm),
            "blocks": [_rich_list_block(inline_items)],
        },
        *_make_rich_button_blocks(btn_rows),
    ]

    fb_lines = [
        f"*{t('welcome.title', lang_norm)}*",
        "",
        intro_text,
        "",
        f"{map_before}[{map_link}]({MAP_BASE_URL}){map_after}",
        "",
        f"> *{t('welcome.commands_summary', lang_norm)}*",
        *(f"> • {item}" for item in commands_items),
    ]
    if is_group:
        fb_lines.extend([">", f"> {t('welcome.group_commands_note', lang_norm)}"])
    fb_lines.extend([
        "",
        f"> *{t('welcome.inline_summary', lang_norm)}*",
        *(f"> • {item}" for item in inline_items),
    ])

    return _ui_cache_set(cache_key, (blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows)))


def build_links_rich_message(lang: str = DEFAULT_LANG) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce il Rich Message per il comando /links (cachato)."""
    lang_norm = resolve_lang(lang)
    cache_key = ("links", lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    ig_prefix = t("links.item_ig_prefix", lang_norm)
    gh_prefix = t("links.item_gh_prefix", lang_norm)
    map_prefix = t("links.item_map_prefix", lang_norm)
    map_host = MAP_BASE_URL.replace("https://", "").replace("http://", "")

    btn_rows = [
        [
            {"text": t("btn.follow_ig", lang_norm), "url": INSTAGRAM_URL},
            {"text": t("btn.repo_github", lang_norm), "url": GITHUB_REPO_URL},
        ]
    ]

    blocks: list = [
        {"type": "heading", "size": 1, "text": t("links.title", lang_norm)},
        {
            "type": "paragraph",
            "text": [
                "• ", ig_prefix, {"type": "url", "text": f"@{INSTAGRAM_HANDLE}", "url": INSTAGRAM_URL}, "\n",
                "• ", gh_prefix, {"type": "url", "text": GITHUB_REPO_SLUG, "url": GITHUB_REPO_URL}, "\n",
                "• ", map_prefix, {"type": "url", "text": map_host, "url": MAP_BASE_URL},
            ],
        },
        *_make_rich_button_blocks(btn_rows),
    ]

    fb_text = "\n".join([
        f"*{t('links.title', lang_norm)}*",
        "",
        f"• [{ig_prefix}@{INSTAGRAM_HANDLE}]({INSTAGRAM_URL})",
        f"• [{gh_prefix}{GITHUB_REPO_SLUG}]({GITHUB_REPO_URL})",
        f"• [{map_prefix}{map_host}]({MAP_BASE_URL})",
    ])
    return _ui_cache_set(cache_key, (blocks, fb_text, _rich_rows_to_inline_markup(btn_rows)))


def build_settings_rich_message(
    lang: str = DEFAULT_LANG,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce la scheda /settings con selettore lingua (cachata)."""
    lang_norm = resolve_lang(lang)
    cache_key = ("settings", lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    lang_label = get_language_label(lang_norm)

    lang_buttons: List[Dict[str, str]] = []
    for code in SUPPORTED_LANGS:
        native = get_language_label(code).upper()
        key = "settings.btn_lang_active" if code == lang_norm else "settings.btn_lang_inactive"
        lang_buttons.append({
            "text": t(key, lang_norm, lang_name=native).strip(),
            "callback_data": f"set|lang|{code}",
        })
    btn_rows = [lang_buttons[i : i + 2] for i in range(0, len(lang_buttons), 2)]

    blocks: list = [
        {"type": "heading", "size": 1, "text": t("settings.title", lang_norm)},
        {"type": "paragraph", "text": t("settings.intro", lang_norm)},
        {
            "type": "table",
            "cells": [
                [
                    {"text": t("common.col_field", lang_norm), "is_header": True, "align": "left"},
                    {"text": t("common.col_detail", lang_norm), "is_header": True, "align": "left"},
                ],
                [
                    {"text": t("settings.row_language", lang_norm), "align": "left"},
                    {"text": lang_label, "align": "left"},
                ],
            ],
        },
        *_make_rich_button_blocks(btn_rows),
    ]

    fb_lines = [
        f"*{t('settings.title', lang_norm)}*",
        "",
        t("settings.intro", lang_norm),
        "",
        f"*{t('settings.row_language', lang_norm)}*: {lang_label}",
    ]
    return _ui_cache_set(cache_key, (blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows)))


def _format_library_hours_table_md(rows_list: List[Dict[str, str]], lang: str = DEFAULT_LANG) -> str:
    col_date = t("common.col_date", lang)
    col_hours = t("common.col_hours", lang)
    w_date = max(len(col_date), *(len(item["date"]) for item in rows_list))
    w_hours = max(len(col_hours), *(len(item["hours"]) for item in rows_list))
    lines = [
        f"{col_date:<{w_date}} | {col_hours:<{w_hours}}",
        f"{'-' * w_date}-+-{'-' * w_hours}",
    ]
    for item in rows_list:
        lines.append(f"{item['date']:<{w_date}} | {item['hours']:<{w_hours}}")
    return "```\n" + "\n".join(lines) + "\n```"


def _extract_place_seats(entity: dict) -> int:
    if (entity.get("category") or "").strip().lower() != "biblioteca":
        return 0
    cap = (entity.get("metadata") or {}).get("capienza")
    try:
        return max(0, int(cap)) if cap is not None else 0
    except (TypeError, ValueError):
        return 0


def _format_place_header(entity: dict, lang: str = DEFAULT_LANG) -> str:
    nome = (entity.get("nome") or "").strip().upper()
    cap_int = _extract_place_seats(entity)
    if cap_int > 0:
        return t("aula.header_with_seats", lang, code=nome, count=cap_int)
    return nome


def _format_place_inline_title(entity: dict, lang: str = DEFAULT_LANG) -> str:
    nome = (entity.get("nome") or "").strip()
    cap_int = _extract_place_seats(entity)
    if cap_int > 0:
        return t("aula.inline_title_with_seats", lang, code=nome, count=cap_int)
    return nome


def build_place_rich_message(
    entity: dict,
    lang: str = DEFAULT_LANG,
    schedule_info: Optional[Dict[str, Any]] = None,
) -> Tuple[list, str, InlineKeyboardMarkup]:
    """Costruisce la scheda Rich Message (formato aula con indirizzo) per biblioteche, musei, uffici e dipartimenti."""
    lang_norm = resolve_lang(lang)
    entity_id = str(entity.get("id") or "")
    cat = (entity.get("category") or "").strip().lower()
    cache_key = (
        ("place", _DATA_VERSION, cat, entity_id, lang_norm)
        if (schedule_info is None and entity_id)
        else None
    )
    if cache_key is not None:
        cached = _ui_cache_get(cache_key)
        if cached is not None:
            return cached

    header_text = _format_place_header(entity, lang=lang_norm)
    address_text = format_place_address(entity.get("indirizzo"), lang=lang_norm)

    blocks: list = [
        {"type": "heading", "size": 1, "text": header_text},
        {"type": "paragraph", "text": {"type": "bold", "text": address_text}},
    ]
    fb_lines = [
        f"*{_escape_md(header_text)}*",
        "",
        f"*{_escape_md(address_text)}*",
    ]

    if schedule_info is not None:
        st_text = schedule_info.get("status_text") or ""
        if st_text:
            blocks.append(_rich_blockquote(st_text))
            fb_lines.append("")
            fb_lines.extend(f"> {line}" for line in st_text.splitlines())

        table_cells = schedule_info.get("table_cells")
        if table_cells:
            blocks.append({"type": "table", "cells": table_cells})

        rows_list = schedule_info.get("rows_list") or []
        if rows_list:
            fb_lines.extend(["", _format_library_hours_table_md(rows_list, lang=lang_norm)])

        for notice in schedule_info.get("notices") or []:
            notice_line = t("place.notice_prefix", lang_norm, notice=notice)
            blocks.append(_rich_blockquote(notice_line))
            fb_lines.extend(["", f"> {notice_line}"])

    buttons: List[Dict[str, str]] = []
    if cat == "biblioteca":
        cb_data = f"libh|{entity_id}"
        if len(cb_data.encode("utf-8")) <= 64 and extract_library_nid(entity):
            btn_label = t("btn.refresh", lang_norm) if schedule_info is not None else t("btn.schedule", lang_norm)
            buttons.append({"text": btn_label, "callback_data": cb_data})

    buttons.append({"text": t("btn.map", lang_norm), "url": f"{MAP_BASE_URL}/{entity_id}"})
    gmaps_url = entity.get("google_maps_url") or (entity.get("links") or {}).get("google_maps")
    if gmaps_url:
        buttons.append({"text": t("btn.google_maps", lang_norm), "url": gmaps_url})

    btn_rows = [buttons]
    blocks.extend(_make_rich_button_blocks(btn_rows))
    result = (blocks, "\n".join(fb_lines), _rich_rows_to_inline_markup(btn_rows))
    if cache_key is not None:
        return _ui_cache_set(cache_key, result)
    return result


async def build_library_with_schedule(
    place_id: str,
    lang: str = DEFAULT_LANG,
) -> Tuple[Optional[list], Optional[str], Optional[InlineKeyboardMarkup]]:
    """Recupera gli orari settimanali SBA della biblioteca e costruisce la scheda aggiornata."""
    lang_norm = resolve_lang(lang)
    if ENABLE_WORKER_API:
        await refresh_venues_from_worker(force=False)
    data = load_aule_data()
    target = next(
        (
            pl
            for pl in (data.get("places") or [])
            if str(pl.get("id") or "") == str(place_id)
            and (pl.get("category") or "").strip().lower() == "biblioteca"
        ),
        None,
    )
    if not target:
        return None, None, None

    nid = extract_library_nid(target)
    if not nid:
        return None, None, None

    now_dt = now_rome()
    monday, sunday = get_week_bounds(now_dt)
    instances = await fetch_sba_opening_hours(nid, monday.isoformat(), sunday.isoformat())
    schedule_info = build_library_weekly_hours_info(instances, now_dt, lang=lang_norm)
    return build_place_rich_message(target, lang=lang_norm, schedule_info=schedule_info)


def build_inline_guide_blocks(lang: str = DEFAULT_LANG) -> list:
    lang_norm = resolve_lang(lang)
    cache_key = ("inline_guide", lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    examples = [
        f"@{BOT_USERNAME} B1",
        f"@{BOT_USERNAME} Fibonacci",
        f"@{BOT_USERNAME} Biblioteca Agraria",
        f"@{BOT_USERNAME} Orto Botanico",
        f"@{BOT_USERNAME} Segreteria Studenti",
        f"@{BOT_USERNAME} Matematica",
    ]
    return _ui_cache_set(cache_key, [
        {"type": "heading", "size": 1, "text": t("inline.guide_heading", lang_norm)},
        {"type": "paragraph", "text": t("inline.guide_body", lang_norm)},
        _rich_list_block(examples),
        *_make_rich_button_blocks([[{"text": t("btn.try_now", lang_norm), "switch_inline_query_current_chat": "B1"}]]),
    ])


def build_inline_instagram_blocks(lang: str = DEFAULT_LANG) -> list:
    lang_norm = resolve_lang(lang)
    cache_key = ("inline_ig", lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    return _ui_cache_set(cache_key, [
        {"type": "heading", "size": 1, "text": t("inline.ig_heading", lang_norm)},
        {"type": "paragraph", "text": t("inline.ig_body", lang_norm, handle=INSTAGRAM_HANDLE)},
        *_make_rich_button_blocks([[{"text": t("btn.open_ig", lang_norm), "url": INSTAGRAM_URL}]]),
    ])


def build_inline_github_blocks(lang: str = DEFAULT_LANG) -> list:
    lang_norm = resolve_lang(lang)
    cache_key = ("inline_gh", lang_norm)
    cached = _ui_cache_get(cache_key)
    if cached is not None:
        return cached
    return _ui_cache_set(cache_key, [
        {"type": "heading", "size": 1, "text": t("inline.gh_heading", lang_norm)},
        {"type": "paragraph", "text": t("inline.gh_body", lang_norm)},
        *_make_rich_button_blocks([[{"text": t("btn.open_repo", lang_norm), "url": GITHUB_REPO_URL}]]),
    ])


# ==============================================================================
# 6. HANDLERS TELEGRAM
# ==============================================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /start (privato: sticker + remove keyboard + benvenuto; gruppo: effimero IT)."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat:
        return
    is_private = chat.type == "private"
    is_group = chat.type in ("group", "supergroup")
    user_id = user.id if (user and is_group) else None
    thread_id = _get_topic_thread_id(update.effective_message, chat)

    if is_private and context.args and context.args[0].strip().lower() == "settings":
        await settings_command(update, context)
        return

    lang = (
        DEFAULT_LANG
        if is_group
        else (await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG)
    )
    if is_private and user and ENABLE_WORKER_API:
        _, lang = await sync_user_profile_to_worker(
            telegram_id=user.id,
            username=user.username,
            first_name=user.first_name,
            detected_lang=resolve_lang(None, user.language_code),
        )

    if is_private and update.message and WELCOME_STICKER_ID:
        try:
            await update.message.reply_sticker(
                WELCOME_STICKER_ID,
                reply_markup=ReplyKeyboardRemove(),
            )
        except Exception as e:
            logger.warning(f"Invio sticker fallito: {e}")

    blocks, fallback_text, fallback_markup = build_welcome_rich_message(is_group=is_group, lang=lang)
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fallback_text,
        fallback_markup=fallback_markup,
        user_id=user_id,
        is_group=is_group,
        message_thread_id=thread_id,
    )


async def links_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /links (effimero nei gruppi in italiano)."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat:
        return
    is_group = chat.type in ("group", "supergroup")
    user_id = user.id if (user and is_group) else None
    thread_id = _get_topic_thread_id(update.effective_message, chat)
    lang = (
        DEFAULT_LANG
        if is_group
        else (await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG)
    )

    blocks, fallback_text, fallback_markup = build_links_rich_message(lang=lang)
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fallback_text,
        fallback_markup=fallback_markup,
        user_id=user_id,
        is_group=is_group,
        message_thread_id=thread_id,
    )


async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce /settings: in privato mostra selettore lingua, nei gruppi rimanda in privato."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return

    if chat.type in ("group", "supergroup"):
        lang = DEFAULT_LANG
        thread_id = _get_topic_thread_id(update.effective_message, chat)
        btn_rows = [[{"text": t("btn.open_private", lang), "url": f"https://t.me/{BOT_USERNAME}?start=settings"}]]
        blocks = [
            {"type": "heading", "size": 1, "text": t("settings.title", lang)},
            {"type": "paragraph", "text": t("settings.group_body", lang)},
            *_make_rich_button_blocks(btn_rows),
        ]
        fb_text = f"*{t('settings.title', lang)}*\n\n{t('settings.group_body', lang)}"
        await send_rich_message_or_fallback(
            bot=context.bot,
            chat_id=chat.id,
            blocks=blocks,
            fallback_text=fb_text,
            fallback_markup=_rich_rows_to_inline_markup(btn_rows),
            user_id=user.id,
            is_group=True,
            message_thread_id=thread_id,
        )
        return

    detected = resolve_lang(None, user.language_code)
    _, lang = await sync_user_profile_to_worker(
        telegram_id=user.id,
        username=user.username,
        first_name=user.first_name,
        detected_lang=detected,
    )
    blocks, fb_text, fb_markup = build_settings_rich_message(lang=lang)
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fb_text,
        fallback_markup=fb_markup,
        is_group=False,
    )


async def handle_group_mention(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce l'evocazione del bot nei gruppi inviando un messaggio di benvenuto effimero."""
    chat = update.effective_chat
    user = update.effective_user
    msg = update.effective_message
    if not chat or not user or not msg:
        return
    text = msg.text or msg.caption or ""
    runtime_username = getattr(context.bot, "username", None) or BOT_USERNAME
    targets = {f"@{BOT_USERNAME.lower()}", f"@{runtime_username.lower()}"}
    if not any(re.search(rf"(?i){re.escape(tgt)}(?![a-z0-9_])", text) for tgt in targets):
        return
    thread_id = _get_topic_thread_id(msg, chat)
    blocks, fallback_text, fallback_markup = build_welcome_rich_message(is_group=True, lang=DEFAULT_LANG)
    await send_rich_message_or_fallback(
        bot=context.bot,
        chat_id=chat.id,
        blocks=blocks,
        fallback_text=fallback_text,
        fallback_markup=fallback_markup,
        user_id=user.id,
        is_group=True,
        message_thread_id=thread_id,
    )


async def inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce la ricerca inline di aule e sale con Rich Messages e icone da xunipibot/core."""
    iq = update.inline_query
    if not iq:
        return
    raw_query = iq.query or ""
    query = raw_query.strip()
    user = iq.from_user
    is_group_ctx = getattr(iq, "chat_type", None) in ("group", "supergroup")
    lang = (
        DEFAULT_LANG
        if is_group_ctx
        else (await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG)
    )

    results: List[InlineQueryResultArticle] = []

    if not query:
        results.append(
            InlineQueryResultArticle(
                id="sugg_guide",
                title=t("inline.guide_title", lang),
                description=t("inline.guide_desc", lang),
                thumbnail_url=ICONS["info"],
                thumbnail_width=INLINE_THUMBNAIL_SIZE,
                thumbnail_height=INLINE_THUMBNAIL_SIZE,
                input_message_content=CustomInputRichMessageContent(build_inline_guide_blocks(lang=lang)),
            )
        )
        results.append(
            InlineQueryResultArticle(
                id="sugg_instagram",
                title=t("inline.ig_title", lang),
                description=t("inline.ig_desc", lang, handle=INSTAGRAM_HANDLE),
                thumbnail_url=ICONS["instagram"],
                thumbnail_width=INLINE_THUMBNAIL_SIZE,
                thumbnail_height=INLINE_THUMBNAIL_SIZE,
                input_message_content=CustomInputRichMessageContent(build_inline_instagram_blocks(lang=lang)),
            )
        )
        results.append(
            InlineQueryResultArticle(
                id="sugg_github",
                title=t("inline.gh_title", lang),
                description=t("inline.gh_desc", lang, repo_slug=GITHUB_REPO_SLUG),
                thumbnail_url=ICONS["github"],
                thumbnail_width=INLINE_THUMBNAIL_SIZE,
                thumbnail_height=INLINE_THUMBNAIL_SIZE,
                input_message_content=CustomInputRichMessageContent(build_inline_github_blocks(lang=lang)),
            )
        )
        await iq.answer(results, cache_time=0, is_personal=True)
        return

    if query and ENABLE_WORKER_API:
        await refresh_venues_from_worker(force=False)

    data = load_aule_data()
    matches = search_all_entities(query, data, lang=lang)

    for kind, payload in matches[:50]:
        if kind == "aula":
            poi, piano, edificio, polo = payload
            codice = (poi.get("codice") or poi.get("nome") or t("common.default_room_upper", lang)).strip()
            cap = poi.get("capienza")
            title_text = (
                t("aula.inline_title_with_seats", lang, code=codice, count=cap)
                if cap and cap > 0
                else codice
            )
            percorso = build_percorso(poi, piano, edificio, polo, lang=lang)
            blocks, _, _ = build_aula_rich_message(poi, piano, edificio, polo, lang=lang)

            edificio_id = piano.get("edificio_id", "")
            polo_id = edificio.get("polo_id", "") if edificio else ""
            thumb_url = get_building_icon_url(edificio_id, polo_id=polo_id, data=data)
            description = percorso
        else:
            entity = payload
            title_text = _format_place_inline_title(entity, lang=lang)
            description = format_place_address(entity.get("indirizzo"), lang=lang)
            blocks, _, _ = build_place_rich_message(entity, lang=lang)
            thumb_url = get_place_icon_url(entity.get("category", ""))

        results.append(
            InlineQueryResultArticle(
                id=str(uuid4()),
                title=title_text,
                description=description,
                thumbnail_url=thumb_url,
                thumbnail_width=INLINE_THUMBNAIL_SIZE,
                thumbnail_height=INLINE_THUMBNAIL_SIZE,
                input_message_content=CustomInputRichMessageContent(blocks),
            )
        )

    button = None if results else InlineQueryResultsButton(text=t("inline.no_room", lang), start_parameter="help")
    await iq.answer(results, cache_time=0, is_personal=True, button=button)


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Gestisce i callback query dai bottoni inline (sched|<aula_id>, libh|<place_id>, set|lang|<code>)."""
    query = update.callback_query
    if not query or not query.data:
        return

    data = query.data.split("|")
    action = data[0]
    user = query.from_user
    chat = query.message.chat if query.message else None
    is_group = bool(chat and chat.type in ("group", "supergroup"))
    lang = (
        DEFAULT_LANG
        if is_group
        else (await get_user_lang(user.id, user.language_code) if user else DEFAULT_LANG)
    )

    if action == "set" and len(data) >= 3 and data[1] == "lang":
        if is_group or not user:
            await query.answer()
            return
        _, resolved = await sync_user_profile_to_worker(
            telegram_id=user.id,
            username=user.username,
            first_name=user.first_name,
            lang=resolve_lang(data[2]),
        )
        await query.answer(t("settings.toast_lang_saved", resolved, lang_name=get_language_label(resolved)))
        blocks, fb_text, fb_markup = build_settings_rich_message(lang=resolved)
        await safe_edit_message(context.bot, query, text=fb_text, rich_blocks=blocks, reply_markup=fb_markup)
        return

    try:
        await query.answer()
    except Exception:
        pass

    if action == "sched" and len(data) >= 2:
        aula_id = data[1]
        blocks, fallback_text, fallback_markup = await build_aula_with_schedule(aula_id, lang=lang)
        if blocks:
            await safe_edit_message(
                context.bot,
                query,
                text=fallback_text,
                rich_blocks=blocks,
                reply_markup=fallback_markup,
            )
    elif action == "libh" and len(data) >= 2:
        place_id = data[1]
        blocks, fallback_text, fallback_markup = await build_library_with_schedule(place_id, lang=lang)
        if blocks:
            await safe_edit_message(
                context.bot,
                query,
                text=fallback_text,
                rich_blocks=blocks,
                reply_markup=fallback_markup,
            )


async def bot_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Error handler globale obbligatorio: logga Conflict, errori di rete e eccezioni."""
    err = context.error
    if isinstance(err, Conflict):
        logger.warning(f"Conflitto polling Telegram (altra istanza attiva?): {err}")
        return
    if isinstance(err, (NetworkError, TimedOut)):
        logger.warning(f"Errore di rete temporaneo Telegram: {err}")
        return
    logger.exception(f"Eccezione non gestita durante l'elaborazione dell'update {update}: {err}")


# ==============================================================================
# 7. LIFECYCLE (POST_INIT, POST_SHUTDOWN, MAIN)
# ==============================================================================

async def post_init(application: Application) -> None:
    """Registra comandi multilingua per scope, carica lo snapshot D1 in cache RAM e avvia keep-alive."""
    try:
        for lang_code in SUPPORTED_LANGS:
            priv_cmds = [
                BotCommand("start", t("cmd.start", lang_code)),
                BotCommand("settings", t("cmd.settings", lang_code)),
                BotCommand("links", t("cmd.links", lang_code)),
            ]
            await application.bot.set_my_commands(
                commands=priv_cmds,
                scope=BotCommandScopeAllPrivateChats(),
                language_code=lang_code,
            )
            if lang_code == DEFAULT_LANG:
                await application.bot.set_my_commands(
                    commands=priv_cmds,
                    scope=BotCommandScopeAllPrivateChats(),
                )
                grp_cmds_ephemeral = [
                    {"command": "start", "description": t("cmd.start", DEFAULT_LANG), "is_ephemeral": True},
                    {"command": "links", "description": t("cmd.links", DEFAULT_LANG), "is_ephemeral": True},
                ]
                try:
                    await application.bot._post(
                        "setMyCommands",
                        data={"commands": grp_cmds_ephemeral, "scope": {"type": "all_group_chats"}},
                    )
                except Exception as e_eph:
                    logger.warning(f"Comandi effimeri per gruppi non supportati ({e_eph}), rimuovo comandi gruppi.")
                    await application.bot.set_my_commands(
                        commands=[],
                        scope=BotCommandScopeAllGroupChats(),
                    )
    except Exception as e:
        logger.warning(f"Configurazione set_my_commands fallita: {e}")

    await refresh_venues_from_worker(force=True)
    start_keepalive_task()


async def post_shutdown(application: Application) -> None:
    """Ferma keep-alive, chiude il client httpx e spegne l'healthcheck HTTP."""
    global _BOT_POLLING_ACTIVE, _http_client
    _BOT_POLLING_ACTIVE = False
    await stop_keepalive_task()
    if _http_client and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None
    await asyncio.to_thread(stop_healthcheck_server)


def main() -> None:
    """Avvia il bot con configurazione sicura da variabili d'ambiente."""
    global TELEGRAM_TOKEN, BOT_SECRET, _BOT_POLLING_ACTIVE

    token = (
        TELEGRAM_TOKEN
        or os.environ.get("TELEGRAM_TOKEN")
        or os.environ.get("BOT_TOKEN")
        or ""
    ).strip()
    if not token:
        logger.error(
            "ERRORE CRITICO: TELEGRAM_TOKEN non trovato nell'ambiente! "
            "Imposta 'TELEGRAM_TOKEN' (o 'BOT_TOKEN')."
        )
        sys.exit(1)

    secret = (BOT_SECRET or os.environ.get("BOT_SECRET") or "").strip()
    if not ENABLE_WORKER_API:
        logger.error(
            "ERRORE CRITICO: CLOUDFLARE_WORKER_URL mancante o ENABLE_WORKER_API=0! "
            "I file locali in data/ non sono più supportati."
        )
        sys.exit(1)
    if not secret:
        logger.error(
            "ERRORE CRITICO: BOT_SECRET non trovato nell'ambiente! "
            "Imposta 'BOT_SECRET'."
        )
        sys.exit(1)

    TELEGRAM_TOKEN = token
    BOT_SECRET = secret
    _BOT_POLLING_ACTIVE = True
    start_healthcheck_server()

    application = (
        Application.builder()
        .token(token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.add_error_handler(bot_error_handler)

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("settings", settings_command))
    application.add_handler(CommandHandler("links", links_command))
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & (filters.Entity("mention") | filters.Regex(rf"(?i)@{re.escape(BOT_USERNAME)}")),
            handle_group_mention,
        )
    )
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_handler(InlineQueryHandler(inline_query))
    # group=1: gira dopo gli handler principali, così /start e /settings non duplicano la sync
    application.add_handler(TypeHandler(Update, track_any_user_handler), group=1)

    if USE_WEBHOOK and resolve_keepalive_url():
        port = int(os.environ.get("PORT", "8443"))
        webhook_base = resolve_keepalive_url().rstrip("/")
        logger.info(f"Avvio {BOT_SERVICE_NAME} in modalità WEBHOOK su porta {port}")
        try:
            application.run_webhook(
                listen="0.0.0.0",
                port=port,
                url_path=token,
                webhook_url=f"{webhook_base}/{token}",
                allowed_updates=Update.ALL_TYPES,
            )
        finally:
            _BOT_POLLING_ACTIVE = False
        return

    logger.info(f"Avvio {BOT_SERVICE_NAME} in modalità POLLING...")
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        _BOT_POLLING_ACTIVE = False


if __name__ == "__main__":
    main()
