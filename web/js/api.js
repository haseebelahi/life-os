// HTTP helpers, offline PUT queue, and small local caches.
// Contract: spec "API (JSON)" — do not change shapes here.

const QUEUE_KEY = 'lifeos.queue.v1';
const CONFIG_CACHE_KEY = 'lifeos.config.v1';
const DAY_CACHE_PREFIX = 'lifeos.daycache.v1.';
const API_TIMEOUT_MS = 8000;
const FLUSH_INTERVAL_MS = 20000;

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

function readJSON(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    if (raw == null) return fallback;
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function writeJSON(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

// ---------- config / day cache (lets the app open offline) ----------

export function saveConfigCache(config) {
  if (config && Array.isArray(config.items)) {
    writeJSON(CONFIG_CACHE_KEY, { items: config.items, weekend_days: config.weekend_days });
  }
}

export function loadConfigCache() {
  const cached = readJSON(CONFIG_CACHE_KEY, null);
  if (Array.isArray(cached)) return { items: cached, weekend_days: null };
  if (cached && Array.isArray(cached.items)) return cached;
  return null;
}

export function saveDayCache(date, day) {
  if (date && day) writeJSON(DAY_CACHE_PREFIX + date, day);
}

export function loadDayCache(date) {
  const day = readJSON(DAY_CACHE_PREFIX + date, null);
  return day && day.date === date ? day : null;
}

// ---------- offline queue ----------

export function readQueue() {
  const q = readJSON(QUEUE_KEY, []);
  if (!Array.isArray(q)) return [];
  return q.filter((e) => e && typeof e.date === 'string' && e.values && typeof e.values === 'object');
}

function writeQueue(q) {
  writeJSON(QUEUE_KEY, q);
}

export function getQueued(date) {
  return readQueue().find((e) => e.date === date) || null;
}

export function queueSize() {
  return readQueue().reduce((n, e) => n + Object.keys(e.values).length + (typeof e.closed === 'boolean' ? 1 : 0), 0);
}

// Merge pending { itemId: value|null } (and an optional closed flag) into the
// queue entry for a date. Later values win.
export function enqueue(date, values, closed) {
  const keys = values ? Object.keys(values) : [];
  const hasClosed = typeof closed === 'boolean';
  if (!keys.length && !hasClosed) return;
  const q = readQueue();
  let entry = q.find((e) => e.date === date);
  if (!entry) {
    entry = { date, values: {}, ts: Date.now() };
    q.push(entry);
  }
  for (const k of keys) entry.values[k] = values[k];
  if (hasClosed) entry.closed = closed;
  entry.ts = Date.now();
  writeQueue(q);
  emit('queued', { date, count: queueSize() });
}

// Keys/flags that were just PUT successfully are superseded on the server:
// drop them from the queue (newer edits added meanwhile stay for the next round).
export function resolveQueued(date, sentValues, sentClosed) {
  const q = readQueue();
  const entry = q.find((e) => e.date === date);
  if (!entry) return;
  for (const k of Object.keys(sentValues || {})) delete entry.values[k];
  if (typeof entry.closed === 'boolean' && typeof sentClosed === 'boolean' && entry.closed === sentClosed) {
    delete entry.closed;
  }
  const keep = Object.keys(entry.values).length > 0 || typeof entry.closed === 'boolean';
  const next = q.filter((e) => e !== entry || keep);
  writeQueue(next);
  if (!keep) emit('changed', { count: queueSize() });
}

// Build the PUT body from an entry snapshot. `values` is optional on the wire.
function queuePayload(snapshot, sentClosed) {
  const payload = {};
  if (Object.keys(snapshot).length) payload.values = snapshot;
  if (typeof sentClosed === 'boolean') payload.closed = sentClosed;
  return payload;
}

async function requestJSON(path, { method = 'GET', body } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), API_TIMEOUT_MS);
  try {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
      cache: 'no-store',
    });
    if (!res.ok) {
      let detail = '';
      try {
        detail = (await res.text()).slice(0, 200);
      } catch { /* ignore */ }
      const err = new Error(`Request failed (${res.status})`);
      err.status = res.status;
      err.detail = detail;
      throw err;
    }
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  getConfig: () => requestJSON('/api/config'),
  getDay: (date) => requestJSON(`/api/day/${encodeURIComponent(date)}`),
  // body: { values?: {itemId: value|null}, closed?: boolean }
  putDay: (date, payload) => requestJSON(`/api/day/${encodeURIComponent(date)}`, { method: 'PUT', body: payload }),
  getRange: (from, to) => requestJSON(`/api/range?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`),
  health: () => requestJSON('/api/health'),
};

export function isOffline() {
  return typeof navigator !== 'undefined' && navigator.onLine === false;
}

// Send queued PUTs one entry at a time. Stops on the first failure and keeps
// the rest for the next trigger (online event, focus, interval, new change).
export async function flushQueue() {
  if (flushing) {
    flushAgain = true;
    return;
  }
  if (isOffline()) return;
  flushing = true;
  try {
    for (;;) {
      const q = readQueue();
      if (!q.length) break;
      const entry = q[0];
      const snapshot = { ...entry.values };
      const keys = Object.keys(snapshot);
      const sentClosed = typeof entry.closed === 'boolean' ? entry.closed : undefined;
      if (!keys.length && sentClosed === undefined) {
        // Defensive: drop an empty entry instead of retrying it forever.
        resolveQueued(entry.date, {}, undefined);
        continue;
      }
      const payload = queuePayload(snapshot, sentClosed);
      let res;
      try {
        res = await api.putDay(entry.date, payload);
      } catch (err) {
        if (err && typeof err.status === 'number' && err.status >= 400 && err.status < 500) {
          // Permanently rejected (e.g. an item was removed from the config):
          // drop it instead of blocking the rest of the queue forever.
          console.warn('[lifeos] dropping rejected queued save', entry.date, err.detail || err.message);
          resolveQueued(entry.date, snapshot, sentClosed);
          emit('changed', { count: queueSize() });
          continue;
        }
        break;
      }
      resolveQueued(entry.date, snapshot, sentClosed);
      emit('synced', { date: entry.date, response: res, fromQueue: true });
      if (!readQueue().length) break;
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
    if (readQueue().length) flushQueue();
  }, FLUSH_INTERVAL_MS);
  // Retry anything left over from a previous session.
  flushQueue();
}
