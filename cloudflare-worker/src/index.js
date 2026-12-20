/**
 * DOVE?UNIPI - CLOUDFLARE WORKER (Unica Fonte di Verità Territoriale su D1)
 *
 * Controllo accessi (fail-closed, zero fallback anonimi):
 *   - GET  /                              -> healthcheck minimo (nessun dato)
 *   - GET  /api/status                    -> scope: bot | esami | admin
 *   - GET  /api/venues/snapshot[?scope=]  -> scope: bot | esami | admin (scope=core | full, supporta ETag)
 *   - GET  /api/venues/resolve?q=...      -> scope: bot | esami | admin
 *   - GET  /api/places[?category=...]     -> scope: bot | admin
 *   - GET  /api/user/settings?telegram_id -> scope: bot | admin (ESAMI_API_KEY bloccata con 403)
 *   - POST /api/user/settings             -> scope: bot | admin (ESAMI_API_KEY bloccata con 403)
 *
 * Secrets (wrangler secret put):
 *   BOT_SECRET     -> accesso completo per dove-unipi-bot
 *   ESAMI_API_KEY  -> accesso read-only minimo per esami-unipi-worker (appelliunipibot)
 *   ADMIN_SECRET   -> opzionale, per gestione/admin
 */

const SUPPORTED_LANGS = new Set(["it", "en"]);
const DEFAULT_LANG = "it";
const NON_IT_FALLBACK_LANG = "en";
const ALLOWED_PLACE_CATEGORIES = new Set([
  "biblioteca",
  "drinking_water",
  "mensa",
  "museo",
  "residenza",
  "ufficio",
  "aula_studio",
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
    const [placesRes, ohRes] = await Promise.all([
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

async function handlePlaces(url, env, corsHeaders) {
  const category = (url.searchParams.get("category") || "").trim().toLowerCase();
  if (category && !ALLOWED_PLACE_CATEGORIES.has(category)) {
    return jsonResponse({ ok: false, error: "invalid_category" }, 400, corsHeaders);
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
  const places = (res.results || []).map((pl) => ({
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

  return jsonResponse({ ok: true, count: places.length, places }, 200, {
    ...corsHeaders,
    "Cache-Control": "private, max-age=300",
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
    return jsonResponse({ ok: true, has_profile: false, lang: DEFAULT_LANG }, 200, {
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

  let resolvedLang = DEFAULT_LANG;
  if (!existing) {
    resolvedLang = explicitLang || detectedLang || DEFAULT_LANG;
    await env.DB.prepare(
      `INSERT INTO user_profiles (telegram_id, username, first_name, lang, is_active, created_at_ms, updated_at_ms)
       VALUES (?, ?, ?, ?, 1, ?, ?)`
    )
      .bind(telegramId, username, firstName, resolvedLang, nowMs, nowMs)
      .run();
  } else {
    resolvedLang = explicitLang || normalizeLangCode(existing.lang) || detectedLang || DEFAULT_LANG;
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
        const auth = requireRole(request, env, ["admin", "bot"], corsHeaders);
        if (auth.response) return auth.response;
        return await handlePlaces(url, env, corsHeaders);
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
