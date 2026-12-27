// Entry point: boot via /api/users, session + PIN flow (multi mode), hash
// router, tab bar, service worker registration.

import {
  api,
  initQueueSync,
  flushQueue,
  saveConfigCache,
  loadConfigCache,
  setApiSession,
  onUnauthorized,
  adoptLegacyKeys,
  clearUserCaches,
  readStoredSession,
  writeStoredSession,
  clearStoredSession,
  queueSize,
} from './js/api.js';
import {
  normalizeItems,
  normalizeWeekendDays,
  normalizeDayTypes,
  resolveTypeOverride,
  dayTypeLabel,
  dayTypeDescription,
} from './js/status.js';
import { todayISO, isValidISO, parseMonthKey, currentMonthKey, weekdayCode } from './js/dates.js';
import { renderToday } from './js/today.js';
import { renderCalendar, resetCalendarState } from './js/calendar.js';
import { renderInsights, resetInsightsCache } from './js/insights.js';
import { mountPicker, mountPin } from './js/auth.js';

const mainEl = document.getElementById('main');
const tabs = [...document.querySelectorAll('.tabbar .tab')];

const state = {
  mode: 'single', // 'single' | 'multi'
  users: [],
  session: null, // { token, user: { id, name } } in multi mode
  ctx: null,
  cleanup: null,
  flow: 'boot', // 'boot' | 'picker' | 'pin' | 'app'
};

let queueSyncStarted = false;

// ---------- auth screen helpers ----------

function setAuthLock(locked) {
  document.body.classList.toggle('auth-locked', Boolean(locked));
}

function stopCurrentScreen() {
  const fn = state.cleanup;
  state.cleanup = null;
  if (typeof fn === 'function') {
    try {
      fn();
    } catch (err) {
      console.error('[lifeos] cleanup failed', err);
    }
  }
}

function resetScreenState() {
  try {
    resetCalendarState();
  } catch { /* ignore */ }
  try {
    resetInsightsCache();
  } catch { /* ignore */ }
}

function markUserHasPin(userId) {
  const u = state.users.find((x) => x.id === userId);
  if (u) u.has_pin = true;
}

// ---------- router ----------

function parseRoute() {
  const raw = (location.hash || '').replace(/^#\/?/, '');
  const [pathPart] = raw.split('?');
  const segs = pathPart
    .split('/')
    .filter(Boolean)
    .map((seg) => {
      try {
        return decodeURIComponent(seg);
      } catch {
        return seg;
      }
    });
  const name = (segs[0] || 'today').toLowerCase();
  const today = todayISO();

  if (name === 'calendar') {
    const cur = currentMonthKey();
    let mk = segs[1] && parseMonthKey(segs[1]) ? segs[1] : cur;
    if (mk > cur) mk = cur;
    return { name: 'calendar', monthKey: mk };
  }
  if (name === 'insights') return { name: 'insights' };
  if (name === 'today') {
    let date = isValidISO(segs[1]) ? segs[1] : today;
    if (date > today) date = today; // no logging the future
    return { name: 'today', date };
  }
  return { name: 'today', date: today };
}

function renderCrash(err) {
  console.error('[lifeos] render failed', err);
  mainEl.innerHTML = `<div class="boot-error card card-pad">
    <h1>Something went wrong</h1>
    <p>The screen failed to render. Reload to try again.</p>
    <button type="button" class="btn-primary" data-action="reload">Reload</button>
  </div>`;
  const btn = mainEl.querySelector('[data-action="reload"]');
  if (btn) btn.addEventListener('click', () => location.reload());
}

function route() {
  if (!state.ctx) return;
  stopCurrentScreen();

  const r = parseRoute();
  const today = todayISO();

  for (const tab of tabs) {
    const active = tab.dataset.tab === r.name;
    if (active) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
    if (tab.dataset.tab === 'today') tab.href = `#/today/${today}`;
  }
  mainEl.classList.toggle('is-wide', r.name === 'calendar');

  if (typeof window.scrollTo === 'function') window.scrollTo(0, 0);

  let nextCleanup = null;
  try {
    if (r.name === 'calendar') nextCleanup = renderCalendar(mainEl, { monthKey: r.monthKey, ctx: state.ctx });
    else if (r.name === 'insights') nextCleanup = renderInsights(mainEl, { ctx: state.ctx });
    else nextCleanup = renderToday(mainEl, { date: r.date, ctx: state.ctx });
  } catch (err) {
    renderCrash(err);
    document.title = 'Life OS';
    return;
  }
  state.cleanup = typeof nextCleanup === 'function' ? nextCleanup : null;

  if (r.name === 'calendar') document.title = 'Calendar · Life OS';
  else if (r.name === 'insights') document.title = 'Insights · Life OS';
  else document.title = r.date === today ? 'Today · Life OS' : `${r.date} · Life OS`;
}

// ---------- boot / picker / PIN / app lifecycle ----------

function showBoot() {
  setAuthLock(true);
  mainEl.classList.remove('is-wide');
  mainEl.innerHTML = '<div class="boot"><div class="boot-mark" aria-hidden="true"></div><p>Loading Life OS…</p></div>';
}

function showBootError() {
  setAuthLock(true);
  mainEl.classList.remove('is-wide');
  const canSwitch = state.mode === 'multi' && Boolean(state.session);
  mainEl.innerHTML = `<div class="boot-error card card-pad">
    <div class="boot-error-mark" aria-hidden="true"></div>
    <h1>Can't reach Life OS</h1>
    <p>The app couldn't load its settings from the server. Check your connection and try again.</p>
    <div class="boot-error-actions">
      <button type="button" class="btn-primary" data-action="retry">Retry</button>
      ${canSwitch ? '<button type="button" class="btn-secondary" data-action="boot-switch">Switch user</button>' : ''}
    </div>
  </div>`;
  const retry = mainEl.querySelector('[data-action="retry"]');
  if (retry) retry.addEventListener('click', () => location.reload());
  const sw = mainEl.querySelector('[data-action="boot-switch"]');
  if (sw) sw.addEventListener('click', () => handleUnauthorized());
  document.title = 'Life OS';
}

function showPicker() {
  state.flow = 'picker';
  stopCurrentScreen();
  setAuthLock(true);
  mainEl.classList.remove('is-wide');
  document.title = 'Life OS';
  if (typeof window.scrollTo === 'function') window.scrollTo(0, 0);
  state.cleanup = mountPicker(mainEl, {
    users: state.users,
    onPick: (user) => showPin(user),
  });
}

function showPin(user) {
  state.flow = 'pin';
  stopCurrentScreen();
  setAuthLock(true);
  mainEl.classList.remove('is-wide');
  document.title = 'Life OS';
  if (typeof window.scrollTo === 'function') window.scrollTo(0, 0);
  state.cleanup = mountPin(mainEl, {
    user,
    onBack: () => showPicker(),
    onSignedIn: (session) => handleSignedIn(session),
    onPinSet: (userId) => markUserHasPin(userId),
  });
}

function handleSignedIn(session) {
  writeStoredSession(session);
  startSession(session);
}

function startQueueSync() {
  if (!queueSyncStarted) {
    queueSyncStarted = true;
    initQueueSync();
  } else {
    flushQueue();
  }
}

function buildCtx(rawConfig, user, fromCache) {
  const items = normalizeItems(rawConfig.items);
  const weekendDays = normalizeWeekendDays(rawConfig.weekend_days);
  const dayTypes = normalizeDayTypes(rawConfig.day_types);
  // Per-person display flag; missing defaults to true (show the day-type control).
  const showDayType = rawConfig.show_day_type !== false;
  const isWeekend = (iso) => weekendDays.has(weekdayCode(iso));
  const defaultDayType = (iso) => (isWeekend(iso) ? 'off' : 'work');
  return {
    items,
    itemsById: new Map(items.map((it) => [it.id, it])),
    scoredItems: items.filter((it) => it.scored),
    weekendDays,
    dayTypes,
    showDayType,
    isWeekend,
    defaultDayType,
    dayTypeLabel: (id) => dayTypeLabel(dayTypes, id),
    dayTypeDescription,
    // Effective-type-aware override helpers (v2.1 day types).
    resolveOverride: (item, typeId) => resolveTypeOverride(item, typeId),
    isOffForType: (item, typeId) => resolveTypeOverride(item, typeId).off,
    // Legacy weekday-default helpers (kept for any older callers).
    isOff: (item, iso) => resolveTypeOverride(item, defaultDayType(iso)).off,
    weekendOverride: (item, iso) => resolveTypeOverride(item, defaultDayType(iso)).override,
    fromCache,
    multi: state.mode === 'multi',
    user: user ? { id: user.id, name: user.name } : null,
    signOut: signOutCurrentUser,
    queueSize,
  };
}

async function enterApp({ user = null } = {}) {
  let rawConfig = null;
  let fromCache = false;
  let authFailed = false;
  try {
    const data = await api.getConfig();
    if (!data || !Array.isArray(data.items)) throw new Error('Unexpected config response');
    rawConfig = { items: data.items, weekend_days: data.weekend_days, day_types: data.day_types, show_day_type: data.show_day_type };
    saveConfigCache(rawConfig);
  } catch (err) {
    if (err && err.status === 401) {
      authFailed = true;
    } else {
      const cached = loadConfigCache();
      if (cached) {
        rawConfig = cached;
        fromCache = true;
      }
    }
  }
  if (authFailed) {
    handleUnauthorized();
    return;
  }
  if (!rawConfig) {
    showBootError();
    return;
  }

  state.ctx = buildCtx(rawConfig, user, fromCache);
  resetScreenState();
  state.flow = 'app';
  setAuthLock(false);
  startQueueSync();
  route();
  flushQueue();
}

function startSession(session) {
  state.session = session;
  setApiSession({ userId: session.user.id, token: session.token, requiresAuth: true });
  adoptLegacyKeys(session.user.id);
  resetScreenState();
  enterApp({ user: session.user });
}

// DELETE the server session, clear this user's caches (queue is kept), and
// return to the picker. Called from the Insights switch-user confirm sheet.
async function signOutCurrentUser() {
  const sess = state.session;
  if (state.mode !== 'multi' || !sess) return;
  try {
    await api.deleteSession();
  } catch { /* best effort — still sign out locally */ }
  if (state.session !== sess) return; // already handled (e.g. a 401 came first)
  stopCurrentScreen();
  clearUserCaches(sess.user.id);
  state.session = null;
  state.ctx = null;
  clearStoredSession();
  setApiSession({ userId: null, token: null, requiresAuth: true });
  resetScreenState();
  showPicker();
}

// Any 401 on an authenticated call (or an explicitly dropped session) lands
// here: keep the user's queue entries, clear the session, and show the picker.
function handleUnauthorized() {
  if (state.mode !== 'multi') return;
  if (!state.session && state.flow !== 'app') return;
  if (state.flow === 'app') stopCurrentScreen();
  state.session = null;
  state.ctx = null;
  clearStoredSession();
  setApiSession({ userId: null, token: null, requiresAuth: true });
  resetScreenState();
  showPicker();
}

async function boot() {
  showBoot();
  onUnauthorized(handleUnauthorized);

  let directory = null;
  try {
    directory = await api.getUsers();
  } catch {
    showBootError();
    return;
  }

  const multi = Boolean(directory && directory.mode === 'multi');
  const rawUsers = directory && Array.isArray(directory.users) ? directory.users : [];
  state.mode = multi ? 'multi' : 'single';
  state.users = rawUsers
    .filter((u) => u && typeof u.id === 'string')
    .map((u) => ({ id: String(u.id), name: String(u.name || u.id), has_pin: Boolean(u.has_pin) }));

  if (!multi) {
    // Single-user mode: behave exactly like v1 (implicit user "default").
    state.session = null;
    setApiSession({ userId: 'default', token: null, requiresAuth: false });
    adoptLegacyKeys('default');
    resetScreenState();
    await enterApp({ user: null });
    return;
  }

  let sess = readStoredSession();
  if (sess && !state.users.some((u) => u.id === sess.user.id)) {
    clearStoredSession();
    sess = null;
  }
  if (sess) {
    const dirUser = state.users.find((u) => u.id === sess.user.id);
    if (dirUser) sess.user = { id: sess.user.id, name: dirUser.name };
    await startSession(sess);
    return;
  }

  setApiSession({ userId: null, token: null, requiresAuth: true });
  showPicker();
}

function registerServiceWorker() {
  if (!('serviceWorker' in navigator)) return;
  const host = location.hostname;
  // Never let a service worker cache local development.
  if (host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]') return;
  const register = () => {
    navigator.serviceWorker.register('./sw.js').catch((err) => {
      console.warn('[lifeos] service worker registration failed', err);
    });
  };
  if (document.readyState === 'complete') register();
  else window.addEventListener('load', register, { once: true });
}

window.addEventListener('hashchange', route);
boot();
registerServiceWorker();
