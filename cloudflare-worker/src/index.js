/**
 * DOVE?UNIPI - CLOUDFLARE WORKER (Unica Fonte di Verità Territoriale su D1)
 *
 * Controllo accessi (fail-closed, zero fallback anonimi):
 *   - GET  /                              -> healthcheck minimo (nessun dato)
 *   - GET  /api/status                    -> scope: bot | esami | admin
 *   - GET  /api/venues/snapshot[?scope=]  -> scope: bot | esami | admin (scope=core | full, supporta ETag)
 *   - GET  /api/venues/resolve?q=...      -> scope: bot | esami | admin
 *   - GET  /api/places[?category=&include=hours,overrides,prices,offers&from_date=&lang=]
 *                                         -> scope: bot | admin (tutte), mense (SOLO category=mensa via Service Binding, ETag/304)
 *   - GET  /api/prices[?place_id=&category=&item_group=&item_code=&audience=&is_promo=&include_inactive=&lang=]
 *                                         -> scope: bot | admin (ETag/304)
 *   - GET  /api/offers[?category=&mode=&offer_type=&status=&place_id=&lang=]
 *                                         -> scope: bot | admin (ETag/304)
 *   - GET  /api/freshness[?max_age_days=] -> scope: bot | admin (scaduti, mai verificati o vecchi)
 *   - GET  /api/user/settings?telegram_id -> scope: bot | admin (ESAMI_API_KEY/MENSE_API_KEY bloccate con 403)
 *   - POST /api/user/settings             -> scope: bot | admin (ESAMI_API_KEY/MENSE_API_KEY bloccate con 403)
 *
 * Secrets (wrangler secret put):
 *   BOT_SECRET     -> accesso completo per dove-unipi-bot
 *   ESAMI_API_KEY  -> accesso read-only minimo per esami-unipi-worker (appelliunipibot)
 *   MENSE_API_KEY  -> accesso read-only blindato per mense-unipi-worker (SOLO GET /api/places?category=mensa + no Origin/Referer + Service Binding)
 *   ADMIN_SECRET   -> opzionale, per gestione/admin
 */

const SUPPORTED_LANGS = new Set(["it", "en"]);
const DEFAULT_LANG = "en";
const BASE_DB_LANG = "it";
const GROUP_LANG = "it";
const NON_IT_FALLBACK_LANG = "en";
const ALLOWED_PLACE_CATEGORIES = new Set([
  "biblioteca",
  "drinking_water",
  "mensa",
  "museo",
  "residenza",
  "ufficio",
  "aula_studio",
  "copisteria",
  "cinema",
  "ciclopi",
  "stazione",
  "cultura",
  "negozio",
  "supermercato",
  "cibo",
  "associazione",
]);

function getAllowedOrigin(env) {
  return String(env.ALLOWED_WEB_ORIGIN || "https://unipi.lamappa.org").replace(/\/+$/, "");
}

function baseSecurityHeaders() {
  return {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
  };
}

function getCorsHeadersForOrigin(origin, allowedOrigin) {
  const headers = {
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Bot-Secret, X-Api-Key, If-None-Match",
    Vary: "Origin",
  };
  if (origin && origin.replace(/\/+$/, "") === allowedOrigin) {
    headers["Access-Control-Allow-Origin"] = allowedOrigin;
  }
  return headers;
}

function jsonResponse(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...baseSecurityHeaders(),
      ...extraHeaders,
    },
  });
}

function timingSafeEqual(a, b) {
  const enc = new TextEncoder();
  const ba = enc.encode(String(a || ""));
  const bb = enc.encode(String(b || ""));
  if (ba.length === 0 || ba.length !== bb.length) return false;
  let diff = 0;
  for (let i = 0; i < ba.length; i++) diff |= ba[i] ^ bb[i];
  return diff === 0;
}

function extractPresentedSecret(request) {
  const auth = request.headers.get("Authorization") || "";
  if (auth.startsWith("Bearer ")) {
    const token = auth.slice(7).trim();
    if (token) return token;
  }
  const botHeader = (request.headers.get("X-Bot-Secret") || "").trim();
  if (botHeader) return botHeader;
  const apiKeyHeader = (request.headers.get("X-Api-Key") || "").trim();
  if (apiKeyHeader) return apiKeyHeader;
  return "";
}

/**
 * Autenticazione fail-closed con ruoli minimi:
 *   - 'admin' -> ADMIN_SECRET
 *   - 'bot'   -> BOT_SECRET
 *   - 'esami' -> ESAMI_API_KEY
 *   - 'mense' -> MENSE_API_KEY
 */
function authenticateRequest(request, env) {
  const presented = extractPresentedSecret(request);
  if (!presented) return null;

  const adminSecret = String(env.ADMIN_SECRET || "").trim();
  if (adminSecret && timingSafeEqual(presented, adminSecret)) return "admin";

  const botSecret = String(env.BOT_SECRET || "").trim();
  if (botSecret && timingSafeEqual(presented, botSecret)) return "bot";

  const esamiKey = String(env.ESAMI_API_KEY || "").trim();
  if (esamiKey && timingSafeEqual(presented, esamiKey)) return "esami";

  const menseKey = String(env.MENSE_API_KEY || "").trim();
  if (menseKey && timingSafeEqual(presented, menseKey)) return "mense";

  return null;
}

function requireRole(request, env, allowedRoles, corsHeaders) {
  const role = authenticateRequest(request, env);
  if (!role) {
    return {
      role: null,
      response: jsonResponse({ ok: false, error: "unauthorized" }, 401, {
        ...corsHeaders,
        "Cache-Control": "no-store",
      }),
    };
  }
  if (!allowedRoles.includes(role)) {
    return {
      role,
      response: jsonResponse({ ok: false, error: "forbidden" }, 403, {
        ...corsHeaders,
        "Cache-Control": "no-store",
      }),
    };
  }
  return { role, response: null };
}

function normalizeRequestedLang(raw) {
  if (!raw) return DEFAULT_LANG;
  const code = String(raw).replace(/_/g, "-").split("-")[0].trim().toLowerCase();
  if (!code || !/^[a-z]{2,3}$/.test(code)) return DEFAULT_LANG;
  return code;
}

async function loadTranslationsMap(env, lang, entityTypes) {
  const map = new Map();
  if (!lang || lang === BASE_DB_LANG || !Array.isArray(entityTypes) || entityTypes.length === 0) {
    return map;
  }
  const langs = lang === NON_IT_FALLBACK_LANG ? [NON_IT_FALLBACK_LANG] : [lang, NON_IT_FALLBACK_LANG];
  const etPh = entityTypes.map(() => "?").join(", ");
  const lgPh = langs.map(() => "?").join(", ");
  try {
    const res = await env.DB.prepare(
      `SELECT entity_type, entity_id, field, lang, value_type, value
       FROM translations
       WHERE entity_type IN (${etPh}) AND lang IN (${lgPh})`
    )
      .bind(...entityTypes, ...langs)
      .all();
    for (const row of res.results || []) {
      const k = `${row.entity_type}|${row.entity_id}|${row.field}`;
      const existing = map.get(k);
      if (!existing || (row.lang === lang && existing.lang !== lang)) {
        map.set(k, {
          lang: row.lang,
          value: row.value_type === "json" ? parseJsonSafe(row.value, null) : row.value,
        });
      }
    }
  } catch {
    // Fallback silenzioso al testo base 'it' se la tabella non fosse ancora presente
  }
  return map;
}

function trValue(trMap, entityType, entityId, field, fallback) {
  const hit = trMap.get(`${entityType}|${entityId}|${field}`);
  if (hit && hit.value !== null && hit.value !== undefined && hit.value !== "") {
    return hit.value;
  }
  return fallback;
}

function normalizeLangCode(candidate) {
  if (!candidate) return null;
  const code = String(candidate).replace(/_/g, "-").split("-")[0].trim().toLowerCase();
  if (!code) return null;
  if (SUPPORTED_LANGS.has(code)) return code;
  return NON_IT_FALLBACK_LANG;
}

function normVenueKey(value) {
  if (!value) return "";
  return String(value)
    .trim()
    .toLowerCase()
    .replace(/[\-_./]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function parseJsonSafe(raw, fallback) {
  if (!raw || typeof raw !== "string") return fallback;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

async function sha256ShortHex(str) {
  const buf = new TextEncoder().encode(str);
  const hash = await crypto.subtle.digest("SHA-256", buf);
  return Array.from(new Uint8Array(hash))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("")
    .slice(0, 16);
}

async function handleStatus(env, corsHeaders) {
  const countsRow = await env.DB.prepare(
    `SELECT
       (SELECT COUNT(*) FROM departments) AS departments,
       (SELECT COUNT(*) FROM poles) AS poles,
       (SELECT COUNT(*) FROM buildings) AS buildings,
       (SELECT COUNT(*) FROM floors) AS floors,
       (SELECT COUNT(*) FROM classrooms) AS classrooms,
       (SELECT COUNT(*) FROM places) AS places,
       (SELECT COUNT(*) FROM place_opening_hours) AS opening_hours,
       (SELECT COUNT(*) FROM place_schedule_overrides) AS schedule_overrides,
       (SELECT COUNT(*) FROM place_prices) AS place_prices,
       (SELECT COUNT(*) FROM offers) AS offers,
       (SELECT COUNT(*) FROM offer_benefits) AS offer_benefits,
       (SELECT COUNT(*) FROM offer_places) AS offer_places,
       (SELECT COUNT(*) FROM offer_price_links) AS offer_price_links,
       (SELECT COUNT(*) FROM translations) AS translations,
       (SELECT COUNT(*) FROM venue_aliases) AS aliases`
  ).first();

  const lastRun = await env.DB.prepare(
    `SELECT run_id, started_at_ms, finished_at_ms, source, status
     FROM sync_runs ORDER BY run_id DESC LIMIT 1`
  ).first();

  return jsonResponse(
    {
      ok: true,
      service: "dove-unipi-worker",
      counts: countsRow || {},
      last_sync: lastRun || null,
    },
    200,
    { ...corsHeaders, "Cache-Control": "private, max-age=60" }
  );
}

async function handleVenuesSnapshot(request, url, env, corsHeaders) {
  const scope = (url.searchParams.get("scope") || "full").trim().toLowerCase();
  if (scope !== "core" && scope !== "full") {
    return jsonResponse({ ok: false, error: "invalid_scope" }, 400, corsHeaders);
  }

  const [dips, poles, blds, floors, rooms] = await Promise.all([
    env.DB.prepare(
      `SELECT dipartimento_id, dip_esami_code, nome, indirizzo, lat, lon,
              website_url, google_maps_url, unimap_url, unipi_url, didattica_email,
              contacts_json, links_json, note, updated_at_ms
       FROM departments ORDER BY dipartimento_id`
    ).all(),
    env.DB.prepare(
      `SELECT polo_id, id_database, nome, type, indirizzo, lat, lon,
              google_maps_url, apple_maps_url, cineca_url, osm_way_ids_json,
              aliases_json, contacts_json, links_json, note, updated_at_ms
       FROM poles ORDER BY polo_id`
    ).all(),
    env.DB.prepare(
      `SELECT edificio_id, polo_id, codice, nome, via, numero_civico, comune, links_json, updated_at_ms
       FROM buildings ORDER BY edificio_id`
    ).all(),
    env.DB.prepare(
      `SELECT piano_id, edificio_id, livello, file_planimetria, links_json, updated_at_ms
       FROM floors ORDER BY piano_id`
    ).all(),
    env.DB.prepare(
      `SELECT aula_id, edificio_id, polo_id, piano_id, livello, codice, nome, tipo, capienza,
              aliases_json, servizi_json, coords_json, links_json, updated_at_ms
       FROM classrooms ORDER BY aula_id`
    ).all(),
  ]);

  const payload = {
    ok: true,
    schema_version: "2.0",
    scope,
    departments: (dips.results || []).map((d) => ({
      dipartimento_id: d.dipartimento_id,
      dip_esami_code: d.dip_esami_code,
      nome: d.nome,
      indirizzo: d.indirizzo,
      lat: d.lat,
      lon: d.lon,
      website_url: d.website_url,
      google_maps_url: d.google_maps_url,
      unimap_url: d.unimap_url,
      unipi_url: d.unipi_url,
      didattica_email: d.didattica_email,
      contacts: parseJsonSafe(d.contacts_json, {}),
      links: parseJsonSafe(d.links_json, {}),
      note: d.note,
    })),
    poles: (poles.results || []).map((p) => ({
      polo_id: p.polo_id,
      id_database: p.id_database,
      nome: p.nome,
      type: p.type,
      indirizzo: p.indirizzo,
      lat: p.lat,
      lon: p.lon,
      google_maps_url: p.google_maps_url,
      apple_maps_url: p.apple_maps_url,
      cineca_url: p.cineca_url,
      osm_way_ids: parseJsonSafe(p.osm_way_ids_json, []),
      aliases: parseJsonSafe(p.aliases_json, []),
      contacts: parseJsonSafe(p.contacts_json, {}),
      links: parseJsonSafe(p.links_json, {}),
      note: p.note,
    })),
    buildings: (blds.results || []).map((b) => ({
      edificio_id: b.edificio_id,
      polo_id: b.polo_id,
      codice: b.codice,
      nome: b.nome,
      via: b.via,
      numero_civico: b.numero_civico,
      comune: b.comune,
      links: parseJsonSafe(b.links_json, {}),
    })),
    floors: (floors.results || []).map((f) => ({
      piano_id: f.piano_id,
      edificio_id: f.edificio_id,
      livello: f.livello,
      file_planimetria: f.file_planimetria,
      links: parseJsonSafe(f.links_json, {}),
    })),
    classrooms: (rooms.results || []).map((c) => ({
      aula_id: c.aula_id,
      edificio_id: c.edificio_id,
      polo_id: c.polo_id,
      piano_id: c.piano_id,
      livello: c.livello,
      codice: c.codice,
      nome: c.nome,
      tipo: c.tipo,
      capienza: c.capienza,
      aliases: parseJsonSafe(c.aliases_json, []),
      servizi: parseJsonSafe(c.servizi_json, []),
      coords: parseJsonSafe(c.coords_json, {}),
      links: parseJsonSafe(c.links_json, {}),
    })),
  };

  if (scope === "full") {
    const [placesRes, ohRes, ovRes, prRes, offRes, benRes, opRes, oplRes] = await Promise.all([
      env.DB.prepare(
        `SELECT place_id, category, nome, aliases_json, polo_id, edificio_id, piano_id, livello,
                indirizzo, lat, lon, website_url, google_maps_url, apple_maps_url,
                contacts_json, links_json, coords_json, osm_ids_json, metadata_json, note
         FROM places ORDER BY category, place_id`
      ).all(),
      env.DB.prepare(
        `SELECT place_id, schedule_kind, weekly_json, chiusure_festive_json, eccezioni_json, note
         FROM place_opening_hours ORDER BY place_id, schedule_kind`
      ).all(),
      env.DB.prepare(
        `SELECT override_id, place_id, schedule_kind, start_date, end_date, is_closed,
                intervals_json, reason_code, note_it, source, updated_at_ms
         FROM place_schedule_overrides ORDER BY place_id, start_date, schedule_kind`
      ).all(),
      env.DB.prepare(
        `SELECT price_id, place_id, item_group, item_code, label_it, audience,
                price_min, price_max, currency, unit, min_qty, max_qty, is_promo,
                valid_from, valid_to, schedule_rule_json, conditions_json, attrs_json,
                note, is_active, source, verified_at_ms, updated_at_ms
         FROM place_prices ORDER BY place_id, item_group, item_code, min_qty`
      ).all(),
      env.DB.prepare(
        `SELECT offer_id, offer_type, mode, status, title, description, place_name,
                indirizzo, lat, lon, categories_json, requirements_json, steps_json,
                redemption_json, contacts_json, links_json, osm_ids_json,
                start_date, expiration_date, note, source, source_url, verified_at_ms, updated_at_ms
         FROM offers ORDER BY offer_id`
      ).all(),
      env.DB.prepare(
        `SELECT benefit_id, offer_id, benefit_type, amount_min, amount_max, original_price,
                currency, billing_period, duration_label, label_it, sort_order
         FROM offer_benefits ORDER BY offer_id, sort_order, benefit_id`
      ).all(),
      env.DB.prepare(
        `SELECT offer_id, place_id FROM offer_places ORDER BY offer_id, place_id`
      ).all(),
      env.DB.prepare(
        `SELECT offer_id, price_id FROM offer_price_links ORDER BY offer_id, price_id`
      ).all(),
    ]);

    payload.places = (placesRes.results || []).map((pl) => ({
      place_id: pl.place_id,
      category: pl.category,
      nome: pl.nome,
      aliases: parseJsonSafe(pl.aliases_json, []),
      polo_id: pl.polo_id,
      edificio_id: pl.edificio_id,
      piano_id: pl.piano_id,
      livello: pl.livello,
      indirizzo: pl.indirizzo,
      lat: pl.lat,
      lon: pl.lon,
      website_url: pl.website_url,
      google_maps_url: pl.google_maps_url,
      apple_maps_url: pl.apple_maps_url,
      contacts: parseJsonSafe(pl.contacts_json, {}),
      links: parseJsonSafe(pl.links_json, {}),
      coords: parseJsonSafe(pl.coords_json, {}),
      osm_ids: parseJsonSafe(pl.osm_ids_json, []),
      metadata: parseJsonSafe(pl.metadata_json, {}),
      note: pl.note,
    }));
    payload.place_opening_hours = (ohRes.results || []).map((oh) => ({
      place_id: oh.place_id,
      schedule_kind: oh.schedule_kind,
      weekly: parseJsonSafe(oh.weekly_json, {}),
      chiusure_festive: parseJsonSafe(oh.chiusure_festive_json, []),
      eccezioni: parseJsonSafe(oh.eccezioni_json, {}),
      note: oh.note,
    }));
    payload.place_schedule_overrides = (ovRes.results || []).map((ov) => ({
      override_id: ov.override_id,
      place_id: ov.place_id,
      schedule_kind: ov.schedule_kind,
      start_date: ov.start_date,
      end_date: ov.end_date,
      is_closed: Boolean(ov.is_closed),
      intervals: parseJsonSafe(ov.intervals_json, null),
      reason_code: ov.reason_code || null,
      note_it: ov.note_it || "",
      source: ov.source || "manual",
      updated_at_ms: ov.updated_at_ms || 0,
    }));
    payload.place_prices = (prRes.results || []).map(mapPriceRow);
    payload.offers = (offRes.results || []).map(mapOfferRow);
    payload.offer_benefits = (benRes.results || []).map(mapOfferBenefitRow);
    payload.offer_places = opRes.results || [];
    payload.offer_price_links = oplRes.results || [];
  }

  const body = JSON.stringify(payload);
  const etag = `"${await sha256ShortHex(body)}"`;
  const clientEtag = (request.headers.get("If-None-Match") || "").trim().replace(/^W\//i, "");
  if (clientEtag && clientEtag === etag) {
    return new Response(null, {
      status: 304,
      headers: {
        ...baseSecurityHeaders(),
        ...corsHeaders,
        ETag: etag,
        "Cache-Control": "private, max-age=300",
      },
    });
  }

  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...baseSecurityHeaders(),
      ...corsHeaders,
      ETag: etag,
      "Cache-Control": "private, max-age=300",
    },
  });
}

async function handleVenuesResolve(url, env, corsHeaders) {
  const rawQuery = url.searchParams.get("q") || "";
  const norm = normVenueKey(rawQuery);
  if (!norm) {
    return jsonResponse({ ok: false, error: "missing_query" }, 400, corsHeaders);
  }
  const compact = norm.replace(/\s+/g, "");
  const rows = await env.DB.prepare(
    `SELECT alias_norm, entity_type, entity_id, source, priority
     FROM venue_aliases
     WHERE alias_norm = ? OR alias_norm = ?
     ORDER BY priority ASC, entity_type ASC
     LIMIT 20`
  )
    .bind(norm, compact)
    .all();

  return jsonResponse(
    {
      ok: true,
      query: rawQuery,
      alias_norm: norm,
      matches: rows.results || [],
    },
    200,
    { ...corsHeaders, "Cache-Control": "private, max-age=300" }
  );
}

const ALLOWED_MENSE_QUERY_PARAMS = new Set(["category", "include", "from_date", "lang"]);
const MENSE_INTERNAL_HOSTNAME = "dove-unipi-worker.internal";

function isAllowedMenseCaller(request, url, env) {
  // Nessuna chiamata da browser (server-to-server puro)
  if ((request.headers.get("Origin") || "").trim() || (request.headers.get("Referer") || "").trim()) {
    return false;
  }
  // Quando attivo, accetta solo richieste provenienti dal Service Binding interno di Cloudflare
  const requireBinding = String(env.REQUIRE_MENSE_SERVICE_BINDING || "0").trim() === "1";
  if (requireBinding && (url.hostname.toLowerCase() !== MENSE_INTERNAL_HOSTNAME || url.port)) {
    return false;
  }
  // Solo query param previsti e senza duplicati (anti HTTP parameter pollution)
  const seen = new Set();
  for (const key of url.searchParams.keys()) {
    if (!ALLOWED_MENSE_QUERY_PARAMS.has(key) || seen.has(key)) return false;
    seen.add(key);
  }
  return seen.has("category");
}

function mapPriceRow(pr) {
  return {
    price_id: pr.price_id,
    place_id: pr.place_id,
    item_group: pr.item_group,
    item_code: pr.item_code,
    label_it: pr.label_it,
    audience: pr.audience,
    price_min: pr.price_min,
    price_max: pr.price_max,
    currency: pr.currency || "EUR",
    unit: pr.unit || "item",
    min_qty: pr.min_qty,
    max_qty: pr.max_qty,
    is_promo: Boolean(pr.is_promo),
    valid_from: pr.valid_from || null,
    valid_to: pr.valid_to || null,
    schedule_rule: parseJsonSafe(pr.schedule_rule_json, null),
    conditions: parseJsonSafe(pr.conditions_json, []),
    attrs: parseJsonSafe(pr.attrs_json, {}),
    note: pr.note || null,
    is_active: Boolean(pr.is_active),
    source: pr.source || "manual",
    verified_at_ms: pr.verified_at_ms || null,
    updated_at_ms: pr.updated_at_ms || 0,
  };
}

function mapOfferRow(off) {
  return {
    offer_id: off.offer_id,
    offer_type: off.offer_type,
    mode: off.mode,
    status: off.status,
    title: off.title,
    description: off.description || null,
    place_name: off.place_name || null,
    indirizzo: off.indirizzo || null,
    lat: off.lat,
    lon: off.lon,
    categories: parseJsonSafe(off.categories_json, []),
    requirements: parseJsonSafe(off.requirements_json, []),
    steps: parseJsonSafe(off.steps_json, []),
    redemption: parseJsonSafe(off.redemption_json, {}),
    contacts: parseJsonSafe(off.contacts_json, {}),
    links: parseJsonSafe(off.links_json, {}),
    osm_ids: parseJsonSafe(off.osm_ids_json, []),
    start_date: off.start_date || null,
    expiration_date: off.expiration_date || null,
    note: off.note || null,
    source: off.source || "manual",
    source_url: off.source_url || null,
    verified_at_ms: off.verified_at_ms || null,
    updated_at_ms: off.updated_at_ms || 0,
  };
}

function mapOfferBenefitRow(b) {
  return {
    benefit_id: b.benefit_id,
    offer_id: b.offer_id,
    benefit_type: b.benefit_type,
    amount_min: b.amount_min,
    amount_max: b.amount_max,
    original_price: b.original_price,
    currency: b.currency || "EUR",
    billing_period: b.billing_period || null,
    duration_label: b.duration_label || null,
    label_it: b.label_it,
    sort_order: b.sort_order || 0,
  };
}

async function handlePrices(request, url, env, corsHeaders) {
  const lang = normalizeRequestedLang(url.searchParams.get("lang"));
  const placeId = (url.searchParams.get("place_id") || "").trim();
  const category = (url.searchParams.get("category") || "").trim().toLowerCase();
  const itemGroup = (url.searchParams.get("item_group") || "").trim().toLowerCase();
  const itemCode = (url.searchParams.get("item_code") || "").trim().toLowerCase();
  const audience = (url.searchParams.get("audience") || "").trim().toLowerCase();
  const isPromoRaw = (url.searchParams.get("is_promo") || "").trim();
  const includeInactive = (url.searchParams.get("include_inactive") || "").trim() === "1";

  if (category && !ALLOWED_PLACE_CATEGORIES.has(category)) {
    return jsonResponse({ ok: false, error: "invalid_category" }, 400, corsHeaders);
  }
  if (isPromoRaw && isPromoRaw !== "0" && isPromoRaw !== "1") {
    return jsonResponse({ ok: false, error: "invalid_is_promo" }, 400, corsHeaders);
  }

  const whereParts = [];
  const params = [];
  if (!includeInactive) whereParts.push("pr.is_active = 1");
  if (placeId) {
    whereParts.push("pr.place_id = ?");
    params.push(placeId);
  }
  if (category) {
    whereParts.push("p.category = ?");
    params.push(category);
  }
  if (itemGroup) {
    whereParts.push("pr.item_group = ?");
    params.push(itemGroup);
  }
  if (itemCode) {
    whereParts.push("pr.item_code = ?");
    params.push(itemCode);
  }
  if (audience) {
    whereParts.push("pr.audience = ?");
    params.push(audience);
  }
  if (isPromoRaw === "0" || isPromoRaw === "1") {
    whereParts.push("pr.is_promo = ?");
    params.push(Number(isPromoRaw));
  }

  const whereSql = whereParts.length > 0 ? `WHERE ${whereParts.join(" AND ")}` : "";
  const orderSql = itemCode
    ? "ORDER BY pr.price_min ASC, pr.place_id ASC, pr.min_qty ASC"
    : "ORDER BY pr.place_id ASC, pr.item_group ASC, pr.item_code ASC, pr.min_qty ASC";

  const stmt = env.DB.prepare(
    `SELECT pr.price_id, pr.place_id, p.category AS place_category, p.nome AS place_nome,
            pr.item_group, pr.item_code, pr.label_it, pr.audience,
            pr.price_min, pr.price_max, pr.currency, pr.unit, pr.min_qty, pr.max_qty,
            pr.is_promo, pr.valid_from, pr.valid_to, pr.schedule_rule_json, pr.conditions_json,
            pr.attrs_json, pr.note, pr.is_active, pr.source, pr.verified_at_ms, pr.updated_at_ms
     FROM place_prices pr
     JOIN places p ON p.place_id = pr.place_id
     ${whereSql}
     ${orderSql}`
  );
  const [res, trMap] = await Promise.all([
    (params.length > 0 ? stmt.bind(...params) : stmt).all(),
    loadTranslationsMap(env, lang, ["place_price"]),
  ]);
  const prices = (res.results || []).map((row) => {
    const mapped = mapPriceRow(row);
    const label = lang === BASE_DB_LANG
      ? mapped.label_it
      : trValue(trMap, "place_price", mapped.price_id, "label", mapped.label_it);
    const conditions = lang === BASE_DB_LANG
      ? mapped.conditions
      : trValue(trMap, "place_price", mapped.price_id, "conditions", mapped.conditions);
    const note = lang === BASE_DB_LANG
      ? mapped.note
      : trValue(trMap, "place_price", mapped.price_id, "note", mapped.note);
    return {
      ...mapped,
      label,
      conditions,
      note,
      place_category: row.place_category,
      place_nome: row.place_nome,
    };
  });

  const body = JSON.stringify({ ok: true, lang, count: prices.length, prices });
  const etag = `"${await sha256ShortHex(body)}"`;
  const clientEtag = (request.headers.get("If-None-Match") || "").trim().replace(/^W\//i, "");
  if (clientEtag && clientEtag === etag) {
    return new Response(null, {
      status: 304,
      headers: { ...baseSecurityHeaders(), ...corsHeaders, ETag: etag, "Cache-Control": "private, max-age=300" },
    });
  }
  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...baseSecurityHeaders(),
      ...corsHeaders,
      ETag: etag,
      "Cache-Control": "private, max-age=300",
    },
  });
}

async function handleOffers(request, url, env, corsHeaders) {
  const lang = normalizeRequestedLang(url.searchParams.get("lang"));
  const statusRaw = (url.searchParams.get("status") || "active").trim().toLowerCase();
  const mode = (url.searchParams.get("mode") || "").trim().toLowerCase();
  const offerType = (url.searchParams.get("offer_type") || "").trim().toLowerCase();
  const category = (url.searchParams.get("category") || "").trim().toLowerCase();
  const placeId = (url.searchParams.get("place_id") || "").trim();

  const whereParts = [];
  const params = [];
  if (statusRaw && statusRaw !== "all") {
    whereParts.push("o.status = ?");
    params.push(statusRaw);
  }
  if (mode) {
    whereParts.push("o.mode = ?");
    params.push(mode);
  }
  if (offerType) {
    whereParts.push("o.offer_type = ?");
    params.push(offerType);
  }
  if (placeId) {
    whereParts.push("EXISTS (SELECT 1 FROM offer_places op WHERE op.offer_id = o.offer_id AND op.place_id = ?)");
    params.push(placeId);
  }

  const whereSql = whereParts.length > 0 ? `WHERE ${whereParts.join(" AND ")}` : "";
  const offStmt = env.DB.prepare(
    `SELECT o.offer_id, o.offer_type, o.mode, o.status, o.title, o.description, o.place_name,
            o.indirizzo, o.lat, o.lon, o.categories_json, o.requirements_json, o.steps_json,
            o.redemption_json, o.contacts_json, o.links_json, o.osm_ids_json,
            o.start_date, o.expiration_date, o.note, o.source, o.source_url, o.verified_at_ms, o.updated_at_ms
     FROM offers o
     ${whereSql}
     ORDER BY o.offer_id`
  );
  const [offRes, benRes, opRes, oplRes, prRes, trMap] = await Promise.all([
    (params.length > 0 ? offStmt.bind(...params) : offStmt).all(),
    env.DB.prepare(
      `SELECT benefit_id, offer_id, benefit_type, amount_min, amount_max, original_price,
              currency, billing_period, duration_label, label_it, sort_order
       FROM offer_benefits ORDER BY offer_id, sort_order, benefit_id`
    ).all(),
    env.DB.prepare(
      `SELECT op.offer_id, op.place_id, p.category AS place_category
       FROM offer_places op
       LEFT JOIN places p ON p.place_id = op.place_id
       ORDER BY op.offer_id, op.place_id`
    ).all(),
    env.DB.prepare(`SELECT offer_id, price_id FROM offer_price_links ORDER BY offer_id, price_id`).all(),
    env.DB.prepare(
      `SELECT price_id, place_id, item_group, item_code, label_it, audience,
              price_min, price_max, currency, unit, min_qty, max_qty, is_promo,
              valid_from, valid_to, schedule_rule_json, conditions_json, attrs_json,
              note, is_active, source, verified_at_ms, updated_at_ms
       FROM place_prices WHERE is_active = 1`
    ).all(),
    loadTranslationsMap(env, lang, ["offer", "offer_benefit", "place_price"]),
  ]);

  const benByOffer = new Map();
  for (const b of benRes.results || []) {
    if (!benByOffer.has(b.offer_id)) benByOffer.set(b.offer_id, []);
    const mappedB = mapOfferBenefitRow(b);
    const benKey = `${mappedB.offer_id}:${mappedB.sort_order}`;
    mappedB.label = lang === BASE_DB_LANG
      ? mappedB.label_it
      : trValue(trMap, "offer_benefit", benKey, "label", mappedB.label_it);
    benByOffer.get(b.offer_id).push(mappedB);
  }
  const placesByOffer = new Map();
  const placeCatsByOffer = new Map();
  for (const op of opRes.results || []) {
    if (!placesByOffer.has(op.offer_id)) placesByOffer.set(op.offer_id, []);
    placesByOffer.get(op.offer_id).push(op.place_id);
    if (op.place_category) {
      if (!placeCatsByOffer.has(op.offer_id)) placeCatsByOffer.set(op.offer_id, new Set());
      placeCatsByOffer.get(op.offer_id).add(String(op.place_category).toLowerCase());
    }
  }
  const pricesById = new Map();
  for (const pr of prRes.results || []) {
    const mappedPr = mapPriceRow(pr);
    mappedPr.label = lang === BASE_DB_LANG
      ? mappedPr.label_it
      : trValue(trMap, "place_price", mappedPr.price_id, "label", mappedPr.label_it);
    pricesById.set(pr.price_id, mappedPr);
  }
  const pricesByOffer = new Map();
  const linkedPriceRowsByOffer = new Map();
  for (const opl of oplRes.results || []) {
    if (!pricesByOffer.has(opl.offer_id)) pricesByOffer.set(opl.offer_id, []);
    pricesByOffer.get(opl.offer_id).push(opl.price_id);
    const prObj = pricesById.get(opl.price_id);
    if (prObj) {
      if (!linkedPriceRowsByOffer.has(opl.offer_id)) linkedPriceRowsByOffer.set(opl.offer_id, []);
      linkedPriceRowsByOffer.get(opl.offer_id).push(prObj);
    }
  }

  let offers = (offRes.results || []).map((row) => {
    const mapped = mapOfferRow(row);
    const placeCats = Array.from(placeCatsByOffer.get(row.offer_id) || []);
    const baseCats = parseJsonSafe(row.categories_json, []);
    return {
      ...mapped,
      title: lang === BASE_DB_LANG ? mapped.title : trValue(trMap, "offer", mapped.offer_id, "title", mapped.title),
      description: lang === BASE_DB_LANG ? mapped.description : trValue(trMap, "offer", mapped.offer_id, "description", mapped.description),
      note: lang === BASE_DB_LANG ? mapped.note : trValue(trMap, "offer", mapped.offer_id, "note", mapped.note),
      requirements: lang === BASE_DB_LANG ? mapped.requirements : trValue(trMap, "offer", mapped.offer_id, "requirements", mapped.requirements),
      steps: lang === BASE_DB_LANG ? mapped.steps : trValue(trMap, "offer", mapped.offer_id, "steps", mapped.steps),
      categories: baseCats.length > 0 ? baseCats : placeCats,
      benefits: benByOffer.get(row.offer_id) || [],
      place_ids: placesByOffer.get(row.offer_id) || [],
      price_ids: pricesByOffer.get(row.offer_id) || [],
      linked_prices: linkedPriceRowsByOffer.get(row.offer_id) || [],
    };
  });
  if (category) {
    offers = offers.filter((o) => o.categories.some((c) => String(c).toLowerCase() === category));
  }

  const body = JSON.stringify({ ok: true, lang, count: offers.length, offers });
  const etag = `"${await sha256ShortHex(body)}"`;
  const clientEtag = (request.headers.get("If-None-Match") || "").trim().replace(/^W\//i, "");
  if (clientEtag && clientEtag === etag) {
    return new Response(null, {
      status: 304,
      headers: { ...baseSecurityHeaders(), ...corsHeaders, ETag: etag, "Cache-Control": "private, max-age=300" },
    });
  }
  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...baseSecurityHeaders(),
      ...corsHeaders,
      ETag: etag,
      "Cache-Control": "private, max-age=300",
    },
  });
}

async function handleFreshness(url, env, corsHeaders) {
  const rawDays = (url.searchParams.get("max_age_days") || "180").trim();
  const maxAgeDays = parseInt(rawDays, 10);
  if (!Number.isFinite(maxAgeDays) || maxAgeDays < 1 || maxAgeDays > 3650) {
    return jsonResponse({ ok: false, error: "invalid_max_age_days" }, 400, corsHeaders);
  }
  const nowMs = Date.now();
  const maxAgeMs = maxAgeDays * 86400000;
  const todayIso = new Date(nowMs).toISOString().slice(0, 10);

  const [prRes, offRes] = await Promise.all([
    env.DB.prepare(
      `SELECT pr.price_id, pr.place_id, p.nome AS place_nome, pr.label_it,
              pr.valid_to, pr.verified_at_ms,
              COALESCE(json_extract(p.links_json, '$.biglietti'), p.website_url) AS source_url
       FROM place_prices pr
       JOIN places p ON p.place_id = pr.place_id
       WHERE pr.is_active = 1
       ORDER BY pr.place_id, pr.price_id`
    ).all(),
    env.DB.prepare(
      `SELECT offer_id, title, expiration_date, verified_at_ms, source_url
       FROM offers
       WHERE status = 'active'
       ORDER BY offer_id`
    ).all(),
  ]);

  const classify = (expiresOn, verifiedAtMs) => {
    if (expiresOn && expiresOn < todayIso) return "expired";
    if (!verifiedAtMs) return "never_verified";
    if (nowMs - verifiedAtMs > maxAgeMs) return "stale";
    return "fresh";
  };

  const items = [];
  const summary = { expired: 0, never_verified: 0, stale: 0, fresh: 0 };

  for (const pr of prRes.results || []) {
    const status = classify(pr.valid_to, pr.verified_at_ms);
    summary[status]++;
    if (status !== "fresh") {
      items.push({
        entity_type: "place_price",
        entity_id: pr.price_id,
        place_id: pr.place_id,
        label: `${pr.place_nome} — ${pr.label_it}`,
        expires_on: pr.valid_to || null,
        verified_at_ms: pr.verified_at_ms || null,
        days_since_verified: pr.verified_at_ms ? Math.floor((nowMs - pr.verified_at_ms) / 86400000) : null,
        freshness_status: status,
        source_url: pr.source_url || null,
      });
    }
  }
  for (const off of offRes.results || []) {
    const status = classify(off.expiration_date, off.verified_at_ms);
    summary[status]++;
    if (status !== "fresh") {
      items.push({
        entity_type: "offer",
        entity_id: off.offer_id,
        place_id: null,
        label: off.title,
        expires_on: off.expiration_date || null,
        verified_at_ms: off.verified_at_ms || null,
        days_since_verified: off.verified_at_ms ? Math.floor((nowMs - off.verified_at_ms) / 86400000) : null,
        freshness_status: status,
        source_url: off.source_url || null,
      });
    }
  }

  return jsonResponse(
    {
      ok: true,
      max_age_days: maxAgeDays,
      summary: {
        ...summary,
        total_issues: summary.expired + summary.never_verified + summary.stale,
      },
      items,
    },
    200,
    { ...corsHeaders, "Cache-Control": "no-store" }
  );
}

async function handlePlaces(request, url, env, role, corsHeaders) {
  const lang = normalizeRequestedLang(url.searchParams.get("lang"));
  const category = (url.searchParams.get("category") || "").trim().toLowerCase();
  const effectiveCors = role === "mense" ? {} : corsHeaders;
  const extraSecurity = role === "mense" ? { "X-Robots-Tag": "noindex, nofollow" } : {};
  if (role === "mense" && (category !== "mensa" || !isAllowedMenseCaller(request, url, env))) {
    return jsonResponse({ ok: false, error: "forbidden" }, 403, {
      ...extraSecurity,
      "Cache-Control": "no-store",
    });
  }
  if (category && !ALLOWED_PLACE_CATEGORIES.has(category)) {
    return jsonResponse({ ok: false, error: "invalid_category" }, 400, corsHeaders);
  }

  const rawInclude = (url.searchParams.get("include") || "").trim().toLowerCase();
  const includeTokens = new Set(
    rawInclude
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
  );
  const includeHours = includeTokens.has("hours") || includeTokens.has("all");
  const includeOverrides = includeTokens.has("overrides") || includeTokens.has("all");
  const includePrices = includeTokens.has("prices") || includeTokens.has("all");
  const includeOffers = includeTokens.has("offers") || includeTokens.has("all");
  const fromDateRaw = (url.searchParams.get("from_date") || "").trim();
  if (fromDateRaw && !/^\d{4}-\d{2}-\d{2}$/.test(fromDateRaw)) {
    return jsonResponse({ ok: false, error: "invalid_from_date" }, 400, corsHeaders);
  }

  const query = category
    ? env.DB.prepare(
        `SELECT place_id, category, nome, aliases_json, polo_id, edificio_id, piano_id, livello,
                indirizzo, lat, lon, website_url, google_maps_url, apple_maps_url,
                contacts_json, links_json, coords_json, osm_ids_json, metadata_json, note
         FROM places WHERE category = ? ORDER BY place_id`
      ).bind(category)
    : env.DB.prepare(
        `SELECT place_id, category, nome, aliases_json, polo_id, edificio_id, piano_id, livello,
                indirizzo, lat, lon, website_url, google_maps_url, apple_maps_url,
                contacts_json, links_json, coords_json, osm_ids_json, metadata_json, note
         FROM places ORDER BY category, place_id`
      );

  const res = await query.all();
  const rows = res.results || [];
  const hoursByPlace = new Map();
  const overridesByPlace = new Map();
  const pricesByPlace = new Map();
  const offersByPlace = new Map();

  if (rows.length > 0 && (includeHours || includeOverrides || includePrices || includeOffers)) {
    const tasks = [];
    if (includeHours) {
      const ohStmt = category
        ? env.DB.prepare(
            `SELECT oh.place_id, oh.schedule_kind, oh.weekly_json, oh.chiusure_festive_json, oh.eccezioni_json, oh.note
             FROM place_opening_hours oh
             JOIN places p ON p.place_id = oh.place_id
             WHERE p.category = ?
             ORDER BY oh.place_id, oh.schedule_kind`
          ).bind(category)
        : env.DB.prepare(
            `SELECT place_id, schedule_kind, weekly_json, chiusure_festive_json, eccezioni_json, note
             FROM place_opening_hours
             ORDER BY place_id, schedule_kind`
          );
      tasks.push(
        ohStmt.all().then((ohRes) => {
          for (const oh of ohRes.results || []) {
            if (!hoursByPlace.has(oh.place_id)) hoursByPlace.set(oh.place_id, {});
            hoursByPlace.get(oh.place_id)[oh.schedule_kind] = {
              weekly: parseJsonSafe(oh.weekly_json, {}),
              chiusure_festive: parseJsonSafe(oh.chiusure_festive_json, []),
              eccezioni: parseJsonSafe(oh.eccezioni_json, {}),
              note: oh.note || null,
            };
          }
        })
      );
    }
    if (includeOverrides) {
      const whereParts = [];
      const ovParams = [];
      if (category) {
        whereParts.push("p.category = ?");
        ovParams.push(category);
      }
      if (fromDateRaw) {
        whereParts.push("ov.end_date >= ?");
        ovParams.push(fromDateRaw);
      }
      const whereSql = whereParts.length > 0 ? `WHERE ${whereParts.join(" AND ")}` : "";
      const ovStmt = env.DB.prepare(
        `SELECT ov.override_id, ov.place_id, ov.schedule_kind, ov.start_date, ov.end_date,
                ov.is_closed, ov.intervals_json, ov.reason_code, ov.note_it,
                ov.source, ov.updated_at_ms
         FROM place_schedule_overrides ov
         JOIN places p ON p.place_id = ov.place_id
         ${whereSql}
         ORDER BY ov.place_id, ov.start_date, ov.schedule_kind`
      );
      const boundOv = ovParams.length > 0 ? ovStmt.bind(...ovParams) : ovStmt;
      tasks.push(
        Promise.all([
          boundOv.all(),
          loadTranslationsMap(env, "en", ["place_schedule_override"]),
        ]).then(([ovRes, ovEnMap]) => {
          for (const ov of ovRes.results || []) {
            if (!overridesByPlace.has(ov.place_id)) overridesByPlace.set(ov.place_id, []);
            const ovKey = `${ov.place_id}:${ov.schedule_kind}:${ov.start_date}:${ov.end_date}`;
            overridesByPlace.get(ov.place_id).push({
              override_id: ov.override_id,
              schedule_kind: ov.schedule_kind,
              start_date: ov.start_date,
              end_date: ov.end_date,
              is_closed: Boolean(ov.is_closed),
              intervals: parseJsonSafe(ov.intervals_json, null),
              reason_code: ov.reason_code || null,
              note_it: ov.note_it || "",
              note_en: trValue(ovEnMap, "place_schedule_override", ovKey, "note", ""),
              source: ov.source || "manual",
              updated_at_ms: ov.updated_at_ms || 0,
            });
          }
        })
      );
    }
    if (includePrices) {
      const prStmt = category
        ? env.DB.prepare(
            `SELECT pr.price_id, pr.place_id, pr.item_group, pr.item_code, pr.label_it,
                    pr.audience, pr.price_min, pr.price_max, pr.currency, pr.unit, pr.min_qty, pr.max_qty,
                    pr.is_promo, pr.valid_from, pr.valid_to, pr.schedule_rule_json, pr.conditions_json,
                    pr.attrs_json, pr.note, pr.is_active, pr.source, pr.verified_at_ms, pr.updated_at_ms
             FROM place_prices pr
             JOIN places p ON p.place_id = pr.place_id
             WHERE p.category = ? AND pr.is_active = 1
             ORDER BY pr.place_id, pr.item_group, pr.item_code, pr.min_qty`
          ).bind(category)
        : env.DB.prepare(
            `SELECT price_id, place_id, item_group, item_code, label_it,
                    audience, price_min, price_max, currency, unit, min_qty, max_qty,
                    is_promo, valid_from, valid_to, schedule_rule_json, conditions_json,
                    attrs_json, note, is_active, source, verified_at_ms, updated_at_ms
             FROM place_prices
             WHERE is_active = 1
             ORDER BY place_id, item_group, item_code, min_qty`
          );
      tasks.push(
        prStmt.all().then((prRes) => {
          for (const pr of prRes.results || []) {
            if (!pricesByPlace.has(pr.place_id)) pricesByPlace.set(pr.place_id, []);
            pricesByPlace.get(pr.place_id).push(mapPriceRow(pr));
          }
        })
      );
    }
    if (includeOffers) {
      const offStmt = category
        ? env.DB.prepare(
            `SELECT op.place_id, o.offer_id, o.offer_type, o.mode, o.status, o.title, o.description,
                    o.place_name, o.indirizzo, o.lat, o.lon, o.categories_json, o.requirements_json,
                    o.steps_json, o.redemption_json, o.contacts_json, o.links_json, o.osm_ids_json,
                    o.start_date, o.expiration_date, o.note, o.source, o.updated_at_ms
             FROM offer_places op
             JOIN places p ON p.place_id = op.place_id
             JOIN offers o ON o.offer_id = op.offer_id
             WHERE p.category = ? AND o.status = 'active'
             ORDER BY op.place_id, o.offer_id`
          ).bind(category)
        : env.DB.prepare(
            `SELECT op.place_id, o.offer_id, o.offer_type, o.mode, o.status, o.title, o.description,
                    o.place_name, o.indirizzo, o.lat, o.lon, o.categories_json, o.requirements_json,
                    o.steps_json, o.redemption_json, o.contacts_json, o.links_json, o.osm_ids_json,
                    o.start_date, o.expiration_date, o.note, o.source, o.updated_at_ms
             FROM offer_places op
             JOIN offers o ON o.offer_id = op.offer_id
             WHERE o.status = 'active'
             ORDER BY op.place_id, o.offer_id`
          );
      tasks.push(
        Promise.all([
          offStmt.all(),
          env.DB.prepare(
            `SELECT benefit_id, offer_id, benefit_type, amount_min, amount_max, original_price,
                    currency, billing_period, duration_label, label_it, sort_order
             FROM offer_benefits ORDER BY offer_id, sort_order, benefit_id`
          ).all(),
        ]).then(([offRes, benRes]) => {
          const benByOffer = new Map();
          for (const b of benRes.results || []) {
            if (!benByOffer.has(b.offer_id)) benByOffer.set(b.offer_id, []);
            benByOffer.get(b.offer_id).push(mapOfferBenefitRow(b));
          }
          for (const row of offRes.results || []) {
            if (!offersByPlace.has(row.place_id)) offersByPlace.set(row.place_id, []);
            offersByPlace.get(row.place_id).push({
              ...mapOfferRow(row),
              benefits: benByOffer.get(row.offer_id) || [],
            });
          }
        })
      );
    }
    await Promise.all(tasks);
  }

  const places = rows.map((pl) => {
    const out = {
      place_id: pl.place_id,
      category: pl.category,
      nome: pl.nome,
      aliases: parseJsonSafe(pl.aliases_json, []),
      polo_id: pl.polo_id,
      edificio_id: pl.edificio_id,
      piano_id: pl.piano_id,
      livello: pl.livello,
      indirizzo: pl.indirizzo,
      lat: pl.lat,
      lon: pl.lon,
      website_url: pl.website_url,
      google_maps_url: pl.google_maps_url,
      apple_maps_url: pl.apple_maps_url,
      contacts: parseJsonSafe(pl.contacts_json, {}),
      links: parseJsonSafe(pl.links_json, {}),
      coords: parseJsonSafe(pl.coords_json, {}),
      osm_ids: parseJsonSafe(pl.osm_ids_json, []),
      metadata: parseJsonSafe(pl.metadata_json, {}),
      note: pl.note,
    };
    if (includeHours) out.opening_hours = hoursByPlace.get(pl.place_id) || {};
    if (includeOverrides) out.schedule_overrides = overridesByPlace.get(pl.place_id) || [];
    if (includePrices) out.prices = pricesByPlace.get(pl.place_id) || [];
    if (includeOffers) out.offers = offersByPlace.get(pl.place_id) || [];
    return out;
  });

  if (lang !== BASE_DB_LANG && places.length > 0) {
    const needed = ["place"];
    if (includeOverrides) needed.push("place_schedule_override");
    if (includePrices) needed.push("place_price");
    if (includeOffers) needed.push("offer", "offer_benefit");
    const trMap = await loadTranslationsMap(env, lang, needed);
    for (const pl of places) {
      pl.note = trValue(trMap, "place", pl.place_id, "note", pl.note);
      if (pl.schedule_overrides) {
        for (const ov of pl.schedule_overrides) {
          const ovKey = `${pl.place_id}:${ov.schedule_kind}:${ov.start_date}:${ov.end_date}`;
          ov.note = trValue(trMap, "place_schedule_override", ovKey, "note", ov.note_en || ov.note_it);
        }
      }
      if (pl.prices) {
        for (const pr of pl.prices) {
          pr.label = trValue(trMap, "place_price", pr.price_id, "label", pr.label_it);
          pr.conditions = trValue(trMap, "place_price", pr.price_id, "conditions", pr.conditions);
          pr.note = trValue(trMap, "place_price", pr.price_id, "note", pr.note);
        }
      }
      if (pl.offers) {
        for (const off of pl.offers) {
          off.title = trValue(trMap, "offer", off.offer_id, "title", off.title);
          off.description = trValue(trMap, "offer", off.offer_id, "description", off.description);
          off.note = trValue(trMap, "offer", off.offer_id, "note", off.note);
          for (const b of off.benefits || []) {
            const benKey = `${b.offer_id}:${b.sort_order}`;
            b.label = trValue(trMap, "offer_benefit", benKey, "label", b.label_it);
          }
        }
      }
    }
  }

  const body = JSON.stringify({ ok: true, count: places.length, places });
  const etag = `"${await sha256ShortHex(body)}"`;
  const clientEtag = (request.headers.get("If-None-Match") || "").trim().replace(/^W\//i, "");
  if (clientEtag && clientEtag === etag) {
    return new Response(null, {
      status: 304,
      headers: {
        ...baseSecurityHeaders(),
        ...effectiveCors,
        ...extraSecurity,
        ETag: etag,
        "Cache-Control": "private, max-age=300",
      },
    });
  }

  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...baseSecurityHeaders(),
      ...effectiveCors,
      ...extraSecurity,
      ETag: etag,
      "Cache-Control": "private, max-age=300",
    },
  });
}

async function handleGetUserSettings(url, env, corsHeaders) {
  const tgIdRaw = url.searchParams.get("telegram_id");
  const telegramId = parseInt(String(tgIdRaw || ""), 10);
  if (!Number.isFinite(telegramId) || telegramId === 0) {
    return jsonResponse({ ok: false, error: "invalid_telegram_id" }, 400, {
      ...corsHeaders,
      "Cache-Control": "no-store",
    });
  }
  const row = await env.DB.prepare(
    `SELECT telegram_id, username, first_name, lang, is_active, updated_at_ms
     FROM user_profiles WHERE telegram_id = ?`
  )
    .bind(telegramId)
    .first();

  if (!row) {
    return jsonResponse({ ok: true, has_profile: false, lang: telegramId < 0 ? GROUP_LANG : DEFAULT_LANG }, 200, {
      ...corsHeaders,
      "Cache-Control": "no-store",
    });
  }
  return jsonResponse(
    {
      ok: true,
      has_profile: true,
      telegram_id: row.telegram_id,
      username: row.username,
      first_name: row.first_name,
      lang: normalizeLangCode(row.lang) || DEFAULT_LANG,
      is_active: Boolean(row.is_active),
      updated_at_ms: row.updated_at_ms,
    },
    200,
    { ...corsHeaders, "Cache-Control": "no-store" }
  );
}

async function handlePostUserSettings(request, env, corsHeaders) {
  let body = null;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "invalid_json" }, 400, {
      ...corsHeaders,
      "Cache-Control": "no-store",
    });
  }

  const telegramId = parseInt(String(body?.telegram_id ?? ""), 10);
  if (!Number.isFinite(telegramId) || telegramId === 0) {
    return jsonResponse({ ok: false, error: "invalid_telegram_id" }, 400, {
      ...corsHeaders,
      "Cache-Control": "no-store",
    });
  }

  const nowMs = Date.now();
  const username = body?.username ? String(body.username).slice(0, 64) : null;
  const firstName = body?.first_name ? String(body.first_name).slice(0, 128) : null;
  const explicitLang = normalizeLangCode(body?.lang);
  const detectedLang = normalizeLangCode(body?.detected_lang);

  const existing = await env.DB.prepare(
    `SELECT telegram_id, lang FROM user_profiles WHERE telegram_id = ?`
  )
    .bind(telegramId)
    .first();

  const fallbackLang = telegramId < 0 ? GROUP_LANG : DEFAULT_LANG;
  let resolvedLang = fallbackLang;
  if (!existing) {
    resolvedLang = telegramId < 0 ? GROUP_LANG : (explicitLang || detectedLang || DEFAULT_LANG);
    await env.DB.prepare(
      `INSERT INTO user_profiles (telegram_id, username, first_name, lang, is_active, created_at_ms, updated_at_ms)
       VALUES (?, ?, ?, ?, 1, ?, ?)`
    )
      .bind(telegramId, username, firstName, resolvedLang, nowMs, nowMs)
      .run();
  } else {
    resolvedLang = telegramId < 0 ? GROUP_LANG : (explicitLang || normalizeLangCode(existing.lang) || detectedLang || DEFAULT_LANG);
    await env.DB.prepare(
      `UPDATE user_profiles
       SET username = COALESCE(?, username),
           first_name = COALESCE(?, first_name),
           lang = ?,
           is_active = 1,
           updated_at_ms = ?
       WHERE telegram_id = ?`
    )
      .bind(username, firstName, resolvedLang, nowMs, telegramId)
      .run();
  }

  return jsonResponse(
    { ok: true, telegram_id: telegramId, lang: resolvedLang, updated_at_ms: nowMs },
    200,
    { ...corsHeaders, "Cache-Control": "no-store" }
  );
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    const allowedOrigin = getAllowedOrigin(env);
    const reqOrigin = (request.headers.get("Origin") || "").trim();
    const corsHeaders = getCorsHeadersForOrigin(reqOrigin, allowedOrigin);

    if (request.method === "OPTIONS") {
      if (reqOrigin && reqOrigin.replace(/\/+$/, "") !== allowedOrigin) {
        return jsonResponse({ ok: false, error: "origin_not_allowed" }, 403, { Vary: "Origin" });
      }
      return new Response(null, { status: 204, headers: corsHeaders });
    }

    if (path === "/" && (request.method === "GET" || request.method === "HEAD")) {
      return jsonResponse({ ok: true, service: "dove-unipi-worker" }, 200, corsHeaders);
    }

    try {
      if (path === "/api/status" && request.method === "GET") {
        const auth = requireRole(request, env, ["admin", "bot", "esami"], corsHeaders);
        if (auth.response) return auth.response;
        return await handleStatus(env, corsHeaders);
      }

      if (path === "/api/venues/snapshot" && request.method === "GET") {
        const auth = requireRole(request, env, ["admin", "bot", "esami"], corsHeaders);
        if (auth.response) return auth.response;
        return await handleVenuesSnapshot(request, url, env, corsHeaders);
      }

      if (path === "/api/venues/resolve" && request.method === "GET") {
        const auth = requireRole(request, env, ["admin", "bot", "esami"], corsHeaders);
        if (auth.response) return auth.response;
        return await handleVenuesResolve(url, env, corsHeaders);
      }

      if (path === "/api/places" && request.method === "GET") {
        const auth = requireRole(request, env, ["admin", "bot", "mense"], corsHeaders);
        if (auth.response) return auth.response;
        return await handlePlaces(request, url, env, auth.role, corsHeaders);
      }

      if (path === "/api/prices" && request.method === "GET") {
        const auth = requireRole(request, env, ["admin", "bot"], corsHeaders);
        if (auth.response) return auth.response;
        return await handlePrices(request, url, env, corsHeaders);
      }

      if (path === "/api/offers" && request.method === "GET") {
        const auth = requireRole(request, env, ["admin", "bot"], corsHeaders);
        if (auth.response) return auth.response;
        return await handleOffers(request, url, env, corsHeaders);
      }

      if (path === "/api/freshness" && request.method === "GET") {
        const auth = requireRole(request, env, ["admin", "bot"], corsHeaders);
        if (auth.response) return auth.response;
        return await handleFreshness(url, env, corsHeaders);
      }

      if (path === "/api/user/settings") {
        const auth = requireRole(request, env, ["admin", "bot"], corsHeaders);
        if (auth.response) return auth.response;
        if (request.method === "GET") return await handleGetUserSettings(url, env, corsHeaders);
        if (request.method === "POST") return await handlePostUserSettings(request, env, corsHeaders);
        return jsonResponse({ ok: false, error: "method_not_allowed" }, 405, corsHeaders);
      }

      return jsonResponse({ ok: false, error: "not_found" }, 404, corsHeaders);
    } catch (err) {
      console.error("Worker error:", err?.message || err);
      return jsonResponse({ ok: false, error: "internal_error" }, 500, {
        ...corsHeaders,
        "Cache-Control": "no-store",
      });
    }
  },
};
