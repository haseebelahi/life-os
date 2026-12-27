// HTTP helpers, session context, offline PUT queue, per-user local caches,
// and legacy (v1) key adoption.
// Contract: spec "API (JSON)" + v2 "multiple family members".

const SESSION_KEY = 'lifeos.session.v1';
const API_TIMEOUT_MS = 8000;
const FLUSH_INTERVAL_MS = 20000;

// Legacy un-namespaced keys from v1 (adopted by the first user who signs in).
const LEGACY_QUEUE_KEY = 'lifeos.queue.v1';
const LEGACY_DAY_CACHE_PREFIX = 'lifeos.daycache.v1.';
const LEGACY_SIMPLE_KEYS = [
  ['lifeos.config.v1', 'config.v1'],
  ['lifeos.collapsed.v1', 'collapsed.v1'],
  ['lifeos.insightsPeriod.v1', 'insightsPeriod.v1'],
  ['lifeos.calSelected.v1', 'calSelected.v1'],
];

// ---------- session / namespace context ----------

let storageUser = null; // user id used for localStorage keys (null = signed out)
let authToken = null; // bearer token (multi mode only)
let authRequired = false; // true in multi mode

export function setApiSession({ userId = null, token = null, requiresAuth = false } = {}) {
  storageUser = userId || null;
  authToken = token || null;
  authRequired = Boolean(requiresAuth);
}

export function getStorageUser() {
  return storageUser;
}

function keyFor(userId, suffix) {
  return `lifeos.u.${userId}.${suffix}`;
}

// Namespaced localStorage key for the current user, or null when signed out.
export function userKey(suffix) {
  return storageUser ? keyFor(storageUser, suffix) : null;
}

// ---------- unauthorized (401) notifications ----------

const unauthorizedListeners = new Set();
let unauthorizedScheduled = false;

export function onUnauthorized(fn) {
  unauthorizedListeners.add(fn);
  return () => unauthorizedListeners.delete(fn);
}

function emitUnauthorized() {
  if (unauthorizedScheduled) return;
  unauthorizedScheduled = true;
  // Let the failing caller settle (e.g. enqueue un-synced values) first.
  setTimeout(() => {
    unauthorizedScheduled = false;
    for (const fn of [...unauthorizedListeners]) {
      try {
        fn();
      } catch (err) {
        console.error('[lifeos] unauthorized listener failed', err);
      }
    }
  }, 0);
}

// ---------- queue events ----------

const listeners = new Set();
let flushing = false;
let flushAgain = false;

function emit(type, detail = {}) {
  for (const fn of [...listeners]) {
    try {
      fn({ type, ...detail });
    } catch (err) {
      console.error('[lifeos] queue listener failed', err);
    }
  }
}

export function subscribeQueue(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

// Let screens know a day was saved (e.g. by a PUT that finished after the
// screen that issued it was already closed).
export function announceSynced(date, response) {
  emit('synced', { date, response, fromQueue: false });
}

// ---------- tiny storage helpers ----------

function readJSON(key, fallback) {
  if (!key) return fallback;
  try {
    const raw = localStorage.getItem(key);
    if (raw == null) return fallback;
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function writeJSON(key, value) {
  if (!key) return false;
  try {
    localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

function storageKeys() {
  const keys = [];
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const k = localStorage.key(i);
      if (k != null) keys.push(k);
    }
  } catch { /* ignore */ }
  return keys;
}

// ---------- config / day cache (lets the app open offline, per user) ----------

export function saveConfigCache(config) {
  const key = userKey('config.v1');
  if (key && config && Array.isArray(config.items)) {
    writeJSON(key, { items: config.items, weekend_days: config.weekend_days, day_types: config.day_types, show_day_type: config.show_day_type });
  }
}

export function loadConfigCache() {
  const key = userKey('config.v1');
  if (!key) return null;
  const cached = readJSON(key, null);
  if (Array.isArray(cached)) return { items: cached, weekend_days: null };
  if (cached && Array.isArray(cached.items)) return cached;
  return null;
}

export function saveDayCache(date, day) {
  const key = userKey(`daycache.v1.${date}`);
  if (key && date && day) writeJSON(key, day);
}

export function loadDayCache(date) {
  const key = userKey(`daycache.v1.${date}`);
  if (!key) return null;
  const day = readJSON(key, null);
  return day && day.date === date ? day : null;
}

// v2.3: after an earlier day in a week changes, drop cached day results for
// later days of the same Monday–Sunday week so stale rest/red/green colours are
// never shown. Also purge any matching service-worker API cache entries.
export function clearLaterWeekDayCaches(date) {
  if (!date) return;
  const [y, m, d] = String(date).split('-').map(Number);
  if (!y || !m || !d) return;
  const base = Date.UTC(y, m - 1, d);
  const dow = (new Date(base).getUTCDay() + 6) % 7; // Monday = 0
  const laterDates = [];
  for (let offset = dow + 1; offset < 7; offset += 1) {
    const dt = new Date(base + offset * 86400000);
    const iso = `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, '0')}-${String(dt.getUTCDate()).padStart(2, '0')}`;
    laterDates.push(iso);
    const key = userKey(`daycache.v1.${iso}`);
    if (key) {
      try { localStorage.removeItem(key); } catch { /* ignore */ }
    }
  }
  if (!laterDates.length) return;
  try {
    if (typeof caches !== 'undefined' && caches && typeof caches.open === 'function') {
      caches.open('lifeos-api-v1').then(async (cache) => {
        const requests = await cache.keys();
        await Promise.all(requests.map(async (req) => {
          try {
            const url = new URL(req.url);
            if (url.pathname === '/api/range') return cache.delete(req);
            if (laterDates.some((iso) => url.pathname === `/api/day/${iso}`)) return cache.delete(req);
          } catch { /* ignore */ }
          return undefined;
        }));
      }).catch(() => {});
    }
  } catch { /* ignore */ }
}

// Clear a user's cached server data (config + day caches). The offline queue
// and small UI preferences are kept; used when switching users.
export function clearUserCaches(userId) {
  if (!userId) return;
  const prefix = `lifeos.u.${userId}.`;
  try {
    localStorage.removeItem(`${prefix}config.v1`);
  } catch { /* ignore */ }
  for (const k of storageKeys()) {
    if (k.startsWith(`${prefix}daycache.v1.`)) {
      try {
        localStorage.removeItem(k);
      } catch { /* ignore */ }
    }
  }
}

// ---------- v1 → v2 legacy key adoption ----------

// Move old un-namespaced keys into the first signed-in user's namespace, then
// delete the old keys. Returns true if anything was adopted.
export function adoptLegacyKeys(userId) {
  if (!userId) return false;
  let adopted = false;

  // 1) offline queue
  try {
    const raw = localStorage.getItem(LEGACY_QUEUE_KEY);
    if (raw != null) {
      let legacyEntries = [];
      try {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) legacyEntries = parsed;
      } catch { legacyEntries = []; }
      const destKey = keyFor(userId, 'queue.v1');
      const existingRaw = readJSON(destKey, []);
      const base = Array.isArray(existingRaw) ? existingRaw : [];
      for (const e of legacyEntries) {
        if (!e || typeof e.date !== 'string' || !e.values || typeof e.values !== 'object' || Array.isArray(e.values)) continue;
        const incoming = { user: userId, date: e.date, values: { ...e.values }, ts: e.ts || Date.now() };
        if (typeof e.closed === 'boolean') incoming.closed = e.closed;
        const cur = base.find((x) => x && x.date === incoming.date && (x.user === userId || !x.user));
        if (cur) {
          // Existing namespaced edits win over legacy ones for the same keys.
          cur.values = { ...incoming.values, ...cur.values };
          if (typeof cur.closed !== 'boolean' && typeof incoming.closed === 'boolean') cur.closed = incoming.closed;
          cur.user = userId;
        } else {
          base.push(incoming);
        }
      }
      writeJSON(destKey, base);
      localStorage.removeItem(LEGACY_QUEUE_KEY);
      adopted = true;
    }
  } catch { /* ignore */ }

  // 2) simple JSON keys
  for (const [legacyKey, suffix] of LEGACY_SIMPLE_KEYS) {
    try {
      const raw = localStorage.getItem(legacyKey);
      if (raw == null) continue;
      const destKey = keyFor(userId, suffix);
      if (localStorage.getItem(destKey) == null) localStorage.setItem(destKey, raw);
      localStorage.removeItem(legacyKey);
      adopted = true;
    } catch { /* ignore */ }
  }

  // 3) per-day caches
  for (const k of storageKeys()) {
    if (!k.startsWith(LEGACY_DAY_CACHE_PREFIX)) continue;
    try {
      const destKey = keyFor(userId, `daycache.v1.${k.slice(LEGACY_DAY_CACHE_PREFIX.length)}`);
      if (localStorage.getItem(destKey) == null) localStorage.setItem(destKey, localStorage.getItem(k) ?? '');
      localStorage.removeItem(k);
      adopted = true;
    } catch { /* ignore */ }
  }

  return adopted;
}

// ---------- offline queue (per-user, entries carry user id) ----------

function queueKey() {
  return userKey('queue.v1');
}

function belongsToCurrentUser(entry) {
  return Boolean(entry) && (entry.user === storageUser || entry.user === undefined);
}

export function readQueue() {
  const raw = readJSON(queueKey(), []);
  if (!Array.isArray(raw)) return [];
  return raw.filter((e) => e && typeof e.date === 'string' && e.values && typeof e.values === 'object' && !Array.isArray(e.values));
}

function writeQueue(q) {
  writeJSON(queueKey(), q);
}

export function getQueued(date) {
  if (!storageUser) return null;
  return readQueue().find((e) => belongsToCurrentUser(e) && e.date === date) || null;
}

export function queueSize() {
  if (!storageUser) return 0;
  return readQueue()
    .filter((e) => belongsToCurrentUser(e))
    .reduce((n, e) => n + Object.keys(e.values).length + (typeof e.closed === 'boolean' ? 1 : 0) + (Object.prototype.hasOwnProperty.call(e, 'day_type') ? 1 : 0), 0);
}

// Merge pending { itemId: value|null } (and optional closed / day_type flags)
// into the queue entry for a date. Later edits win. Entries carry the user id.
export function enqueue(date, values, closed, dayType) {
  if (!storageUser) return;
  const keys = values ? Object.keys(values) : [];
  const hasClosed = typeof closed === 'boolean';
  const hasDayType = dayType !== undefined;
  if (!keys.length && !hasClosed && !hasDayType) return;
  const q = readQueue();
  let entry = q.find((e) => e.date === date && e.user === storageUser);
  if (!entry) {
    entry = { user: storageUser, date, values: {}, ts: Date.now() };
    q.push(entry);
  }
  for (const k of keys) entry.values[k] = values[k];
  if (hasClosed) entry.closed = closed;
  if (hasDayType) entry.day_type = dayType; // string id or null (use default)
  entry.ts = Date.now();
  writeQueue(q);
  emit('queued', { date, count: queueSize() });
}

// Keys/flags that were just PUT successfully are superseded on the server:
// drop them from the queue (newer edits added meanwhile stay for the next round).
export function resolveQueued(date, sentValues, sentClosed, sentDayType) {
  if (!storageUser) return;
  const q = readQueue();
  const entry = q.find((e) => belongsToCurrentUser(e) && e.date === date);
  if (!entry) return;
  for (const k of Object.keys(sentValues || {})) delete entry.values[k];
  if (typeof entry.closed === 'boolean' && typeof sentClosed === 'boolean' && entry.closed === sentClosed) {
    delete entry.closed;
  }
  if (Object.prototype.hasOwnProperty.call(entry, 'day_type') && sentDayType !== undefined && entry.day_type === sentDayType) {
    delete entry.day_type;
  }
  const keep = Object.keys(entry.values).length > 0 || typeof entry.closed === 'boolean' || Object.prototype.hasOwnProperty.call(entry, 'day_type');
  const next = q.filter((e) => e !== entry || keep);
  writeQueue(next);
  if (!keep) emit('changed', { count: queueSize() });
}

// Build the PUT body from an entry snapshot. Each part is optional on the wire.
function queuePayload(snapshot, sentClosed, sentDayType) {
  const payload = {};
  if (Object.keys(snapshot).length) payload.values = snapshot;
  if (typeof sentClosed === 'boolean') payload.closed = sentClosed;
  if (sentDayType !== undefined) payload.day_type = sentDayType;
  return payload;
}

// ---------- HTTP ----------

async function requestJSON(path, { method = 'GET', body, skipAuth = false } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), API_TIMEOUT_MS);
  try {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const sentToken = !skipAuth && Boolean(authToken);
    if (sentToken) headers.Authorization = `Bearer ${authToken}`;
    const res = await fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
      cache: 'no-store',
    });
    if (!res.ok) {
      let text = '';
      let data = null;
      try {
        text = await res.text();
        if (text) {
          try {
            data = JSON.parse(text);
          } catch { data = null; }
        }
      } catch { /* ignore */ }
      const err = new Error(`Request failed (${res.status})`);
      err.status = res.status;
      err.detail = (data && typeof data.detail === 'string' ? data.detail : text).slice(0, 200);
      err.data = data;
      if (res.status === 401 && sentToken) emitUnauthorized();
      throw err;
    }
    if (res.status === 204) return null;
    const text = await res.text();
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch {
      return null;
    }
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  // auth / users
  getUsers: () => requestJSON('/api/users', { skipAuth: true }),
  createSession: (userId, pin) => requestJSON('/api/session', { method: 'POST', body: { user_id: userId, pin }, skipAuth: true }),
  getSession: () => requestJSON('/api/session'),
  deleteSession: () => requestJSON('/api/session', { method: 'DELETE' }),
  // data
  getConfig: () => requestJSON('/api/config'),
  getDay: (date) => requestJSON(`/api/day/${encodeURIComponent(date)}`),
  // body: { values?: {itemId: value|null}, closed?: boolean }
  putDay: (date, payload) => requestJSON(`/api/day/${encodeURIComponent(date)}`, { method: 'PUT', body: payload }),
  getRange: (from, to) => requestJSON(`/api/range?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`),
  health: () => requestJSON('/api/health', { skipAuth: true }),
};

// ---------- session storage (lifeos.session.v1 = {token, user}) ----------

export function readStoredSession() {
  const sess = readJSON(SESSION_KEY, null);
  if (!sess || typeof sess !== 'object') return null;
  if (typeof sess.token !== 'string' || !sess.token) return null;
  if (!sess.user || typeof sess.user !== 'object' || typeof sess.user.id !== 'string') return null;
  return { token: sess.token, user: { id: sess.user.id, name: String(sess.user.name || sess.user.id) } };
}

export function writeStoredSession(session) {
  writeJSON(SESSION_KEY, { token: session.token, user: { id: session.user.id, name: session.user.name } });
}

export function clearStoredSession() {
  try {
    localStorage.removeItem(SESSION_KEY);
  } catch { /* ignore */ }
}

export function isOffline() {
  return typeof navigator !== 'undefined' && navigator.onLine === false;
}

// ---------- queue flushing ----------

// Send queued PUTs one entry at a time for the signed-in user only, with that
// user's token. Stops on the first failure and keeps the rest for the next
// trigger (online event, focus, interval, next sign-in).
export async function flushQueue() {
  if (flushing) {
    flushAgain = true;
    return;
  }
  if (!storageUser || isOffline()) return;
  if (authRequired && !authToken) return;
  flushing = true;
  try {
    for (;;) {
      const q = readQueue();
      const entry = q.find((e) => belongsToCurrentUser(e));
      if (!entry) break;
      const snapshot = { ...entry.values };
      const keys = Object.keys(snapshot);
      const sentClosed = typeof entry.closed === 'boolean' ? entry.closed : undefined;
      const sentDayType = Object.prototype.hasOwnProperty.call(entry, 'day_type') ? entry.day_type : undefined;
      if (!keys.length && sentClosed === undefined && sentDayType === undefined) {
        // Defensive: drop an empty entry instead of retrying it forever.
        resolveQueued(entry.date, {}, undefined, undefined);
        continue;
      }
      const payload = queuePayload(snapshot, sentClosed, sentDayType);
      let res;
      try {
        res = await api.putDay(entry.date, payload);
      } catch (err) {
        if (err && err.status === 401) break; // keep queue for next sign-in
        if (err && typeof err.status === 'number' && err.status >= 400 && err.status < 500) {
          // Permanently rejected (e.g. an item was removed from the config):
          // drop it instead of blocking the rest of the queue forever.
          console.warn('[lifeos] dropping rejected queued save', entry.date, err.detail || err.message);
          resolveQueued(entry.date, snapshot, sentClosed, sentDayType);
          emit('changed', { count: queueSize() });
          continue;
        }
        break;
      }
      resolveQueued(entry.date, snapshot, sentClosed, sentDayType);
      emit('synced', { date: entry.date, response: res, fromQueue: true });
      if (!readQueue().some((e) => belongsToCurrentUser(e))) break;
    }
  } finally {
    flushing = false;
    if (flushAgain) {
      flushAgain = false;
      queueMicrotask(() => { flushQueue(); });
    }
  }
}

export function initQueueSync() {
  window.addEventListener('online', () => { flushQueue(); });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') flushQueue();
  });
  setInterval(() => {
    if (queueSize() > 0) flushQueue();
  }, FLUSH_INTERVAL_MS);
  // Retry anything left over from a previous session.
  flushQueue();
}
