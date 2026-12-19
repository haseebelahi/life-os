// Entry point: boot, config load, hash router, tab bar, service worker registration.

import { api, initQueueSync, saveConfigCache, loadConfigCache } from './js/api.js';
import {
  normalizeItems,
  normalizeWeekendDays,
  isItemOff,
  weekendOverrideFor,
} from './js/status.js';
import { todayISO, isValidISO, parseMonthKey, currentMonthKey, weekdayCode } from './js/dates.js';
import { renderToday } from './js/today.js';
import { renderCalendar } from './js/calendar.js';
import { renderInsights } from './js/insights.js';

const mainEl = document.getElementById('main');
const tabs = [...document.querySelectorAll('.tabbar .tab')];

let ctx = null;
let cleanup = null;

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
  if (!ctx) return;
  if (cleanup) {
    try {
      cleanup();
    } catch (err) {
      console.error('[lifeos] cleanup failed', err);
    }
    cleanup = null;
  }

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
    if (r.name === 'calendar') nextCleanup = renderCalendar(mainEl, { monthKey: r.monthKey, ctx });
    else if (r.name === 'insights') nextCleanup = renderInsights(mainEl, { ctx });
    else nextCleanup = renderToday(mainEl, { date: r.date, ctx });
  } catch (err) {
    renderCrash(err);
    document.title = 'Life OS';
    return;
  }
  cleanup = typeof nextCleanup === 'function' ? nextCleanup : null;

  if (r.name === 'calendar') document.title = 'Calendar · Life OS';
  else if (r.name === 'insights') document.title = 'Insights · Life OS';
  else document.title = r.date === today ? 'Today · Life OS' : `${r.date} · Life OS`;
}

function renderBootError() {
  mainEl.innerHTML = `<div class="boot-error card card-pad">
    <div class="boot-error-mark" aria-hidden="true"></div>
    <h1>Can't reach Life OS</h1>
    <p>The app couldn't load its settings from the server. Check your connection and try again.</p>
    <button type="button" class="btn-primary" data-action="retry">Retry</button>
  </div>`;
  const btn = mainEl.querySelector('[data-action="retry"]');
  if (btn) btn.addEventListener('click', () => location.reload());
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

async function boot() {
  mainEl.innerHTML = '<div class="boot"><div class="boot-mark" aria-hidden="true"></div><p>Loading Life OS…</p></div>';

  let rawConfig = null;
  let fromCache = false;
  try {
    const data = await api.getConfig();
    if (!data || !Array.isArray(data.items)) throw new Error('Unexpected config response');
    rawConfig = { items: data.items, weekend_days: data.weekend_days };
    saveConfigCache(rawConfig);
  } catch {
    const cached = loadConfigCache();
    if (cached) {
      rawConfig = cached;
      fromCache = true;
    }
  }

  if (!rawConfig) {
    renderBootError();
    return;
  }

  const items = normalizeItems(rawConfig.items);
  const weekendDays = normalizeWeekendDays(rawConfig.weekend_days);
  ctx = {
    items,
    itemsById: new Map(items.map((it) => [it.id, it])),
    scoredItems: items.filter((it) => it.scored),
    weekendDays,
    isWeekend: (iso) => weekendDays.has(weekdayCode(iso)),
    isOff: (item, iso) => isItemOff(item, iso, weekendDays),
    weekendOverride: (item, iso) => weekendOverrideFor(item, iso, weekendDays),
    fromCache,
  };

  initQueueSync();
  window.addEventListener('hashchange', route);
  route();
  registerServiceWorker();
}

boot();
