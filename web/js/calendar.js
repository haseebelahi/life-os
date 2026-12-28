// Calendar screen: month heatmap + item selector + 30-day habit strip.

import { api, userKey } from './api.js';
import { esc } from './util.js';
import {
  todayISO,
  addDaysISO,
  parseMonthKey,
  monthStartISO,
  monthEndISO,
  addMonths,
  currentMonthKey,
  daysInMonth,
  monthLabel,
  formatDayTitle,
  formatLong,
  formatShort,
  rangeISO,
  parseISO,
  pad2,
} from './dates.js';
import { isItemActive, normalizeStatus, overallStatus, pctText, statusWord, dayOffLabel, isDayOffOn } from './status.js';
import { ICON } from './icons.js';

const MONTH_CACHE_LIMIT = 24;

const monthCache = new Map(); // monthKey -> Map(date -> day)
let stripCache = null; // { today, days: Map }
let selectedKey = readSelection();

function readSelection() {
  try {
    const key = userKey('calSelected.v1');
    if (!key) return 'overall';
    const v = localStorage.getItem(key);
    return v && typeof v === 'string' ? v : 'overall';
  } catch {
    return 'overall';
  }
}

function writeSelection(key) {
  try {
    const storageKey = userKey('calSelected.v1');
    if (storageKey) localStorage.setItem(storageKey, key);
  } catch { /* ignore */ }
}

// Called when the signed-in user changes: drop all in-memory data and reload
// the (namespaced) saved selection for the new user.
export function resetCalendarState() {
  monthCache.clear();
  stripCache = null;
  selectedKey = readSelection();
}

// v2.3: an edit on an earlier day in a week can change later days' weekly
// scores, so drop cached range data; calendars fetch fresh when opened.
export function invalidateCalendarCaches() {
  monthCache.clear();
  stripCache = null;
}

function cacheMonth(key, map) {
  monthCache.set(key, map);
  if (monthCache.size > MONTH_CACHE_LIMIT) {
    monthCache.delete(monthCache.keys().next().value);
  }
}

function mapDays(res) {
  const map = new Map();
  const days = Array.isArray(res && res.days) ? res.days : [];
  for (const day of days) {
    if (day && typeof day.date === 'string') map.set(day.date, day);
  }
  return map;
}

// Effective day type for a calendar day: server-provided `day_type`, else the
// weekday default (tolerates older server responses without day_type fields).
function typeForDay(ctx, day, iso) {
  return day && typeof day.day_type === 'string' ? day.day_type : ctx.defaultDayType(iso);
}

function dayTypeMeta(ctx, day, iso) {
  const def = ctx.defaultDayType(iso);
  const effective = day && typeof day.day_type === 'string' ? day.day_type : def;
  const explicit = Boolean(day && day.day_type_set === true);
  return { effective, explicit, changed: explicit && effective !== def };
}

function statusFor(ctx, day, key, iso) {
  if (key === 'overall') return day ? overallStatus(day) : 'none';
  const item = ctx.itemsById.get(key);
  if (day && day.scores && day.scores[key] && typeof day.scores[key].status === 'string') {
    return normalizeStatus(day.scores[key].status);
  }
  if (item && !isItemActive(item, iso)) return 'inactive';
  if (item && ctx.isOffForType(item, typeForDay(ctx, day, iso))) return 'off';
  return 'none';
}

export function renderCalendar(root, { monthKey, ctx }) {
  const today = todayISO();
  const curMonth = currentMonthKey();
  const parsed = parseMonthKey(monthKey);
  let y;
  let m;
  let mk;
  if (parsed && monthKey <= curMonth) {
    y = parsed.y;
    m = parsed.m;
    mk = monthKey;
  } else {
    const cur = parseMonthKey(curMonth);
    y = cur.y;
    m = cur.m;
    mk = curMonth;
  }

  const dim = daysInMonth(y, m);
  const firstISO = monthStartISO(y, m);
  const lastISO = monthEndISO(y, m);
  const gridTo = lastISO < today ? lastISO : today;
  const stripFrom = addDaysISO(today, -29);
  const stripTo = today;

  // Fall back to "Overall" if the stored selection is unknown.
  const validKeys = new Set(['overall', ...ctx.scoredItems.map((it) => it.id)]);
  if (!validKeys.has(selectedKey)) selectedKey = 'overall';

  let alive = true;
  let failures = 0;
  let monthDays = monthCache.get(mk) || null;
  let stripDays = stripCache && stripCache.today === today ? stripCache.days : null;

  const lead = (parseISO(firstISO).getDay() + 6) % 7; // Monday-first grid
  const monthTitle = monthLabel(y, m);

  const selectedItem = () => (selectedKey === 'overall' ? null : ctx.itemsById.get(selectedKey) || null);
  const selectedLabel = () => (selectedKey === 'overall' ? 'Overall' : (selectedItem()?.label || 'Overall'));

  const chipsHtml = () => {
    const list = [{ id: 'overall', label: 'Overall' }, ...ctx.scoredItems.map((it) => ({ id: it.id, label: it.label }))];
    return list
      .map((c) => `<button type="button" class="filter-chip" data-action="select-item" data-key="${esc(c.id)}" aria-pressed="${c.id === selectedKey}">${esc(c.label)}</button>`)
      .join('');
  };

  root.innerHTML = `<section class="screen calendar-screen">
    <header class="page-head">
      <div class="page-head-text">
        <p class="eyebrow">Calendar</p>
        <h1 class="page-title">${esc(monthTitle)}</h1>
      </div>
      <div class="month-nav">
        <button type="button" class="icon-btn" data-action="prev-month" aria-label="Previous month">${ICON.chevronLeft}</button>
        <button type="button" class="icon-btn" data-action="next-month" aria-label="Next month" ${mk >= curMonth ? 'disabled' : ''}>${ICON.chevronRight}</button>
      </div>
    </header>
    <div data-role="notice" hidden></div>
    <div class="chip-row" role="group" aria-label="Colour calendar by">${chipsHtml()}</div>
    <section class="card cal-card" aria-label="${esc(monthTitle)} heatmap">
      <div class="cal-weekdays" aria-hidden="true"><span>Mon</span><span>Tue</span><span>Wed</span><span>Thu</span><span>Fri</span><span>Sat</span><span>Sun</span></div>
      <div class="cal-grid" data-role="grid" role="group" aria-label="Days of ${esc(monthTitle)}"></div>
      <div class="legend" data-role="legend" aria-hidden="true"></div>
    </section>
    <section class="card habit-card" aria-label="Habit strip, last 30 days">
      <div class="habit-head">
        <h2 class="card-title">Habit strip</h2>
        <span class="card-sub">Last 30 days · ${esc(formatShort(stripFrom))} – ${esc(formatShort(today))}</span>
      </div>
      <div class="habit-wrap" data-role="habit-wrap">
        <div class="habit-scroll" data-role="habit"></div>
      </div>
    </section>
  </section>`;

  const screenEl = root.firstElementChild;
  const gridEl = screenEl.querySelector('[data-role="grid"]');
  const legendEl = screenEl.querySelector('[data-role="legend"]');
  const habitEl = screenEl.querySelector('[data-role="habit"]');
  const noticeEl = screenEl.querySelector('[data-role="notice"]');
  const chipRowEl = screenEl.querySelector('.chip-row');

  function showNotice() {
    if (!noticeEl) return;
    noticeEl.hidden = false;
    noticeEl.className = 'notice';
    noticeEl.textContent = "Offline — couldn't refresh calendar data.";
  }

  function restOrStatusWord(item, day, status) {
    if (status === 'rest' && item && dayOffLabel(item) && day && day.values && isDayOffOn(item, day.values[item.id])) {
      return dayOffLabel(item);
    }
    return statusWord(status);
  }

  function cellLabel(iso, status, day, typeInfo) {
    const long = formatLong(iso);
    let base;
    if (selectedKey === 'overall') {
      if (status === 'none') base = `${long}: not logged`;
      else {
        const score = day && day.overall ? day.overall.score : null;
        base = status === 'in_progress'
          ? `${long}: in progress${score != null ? ` ${pctText(score)}` : ''}`
          : `${long}: overall ${pctText(score)}`;
      }
    } else {
      base = `${long}: ${selectedLabel()} — ${restOrStatusWord(selectedItem(), day, status)}`;
    }
    if (typeInfo && typeInfo.explicit && ctx.showDayType !== false) base += `, day type: ${ctx.dayTypeLabel(typeInfo.effective)}`;
    return base;
  }

  function renderLegend() {
    const item = selectedItem();
    const hideTypes = ctx.showDayType === false;
    legendEl.classList.toggle('legend-no-types', hideTypes);
    const changed = hideTypes ? '' : '<span class="legend-type"><i class="legend-mark" aria-hidden="true"></i>Changed day type</span>';
    const restLabel = item && dayOffLabel(item) ? dayOffLabel(item) : 'Rest day';
    const rest = item && (item.weekly_target != null || dayOffLabel(item))
      ? `<span><i data-status="rest"></i>${esc(restLabel)}</span>`
      : '';
    if (!item) {
      legendEl.innerHTML = `<span><i data-status="green"></i>80%+</span><span><i data-status="yellow"></i>55–79%</span><span><i data-status="red"></i>Below 55%</span><span><i data-status="pending"></i>In progress</span><span><i data-status="none"></i>Not logged</span>${changed}`;
    } else {
      legendEl.innerHTML = `<span><i data-status="green"></i>Green</span><span><i data-status="yellow"></i>Yellow</span><span><i data-status="red"></i>Red</span>${rest}<span><i data-status="pending"></i>Pending</span><span><i data-status="none"></i>Not logged</span>${changed}`;
    }
  }

  function renderGrid() {
    if (!gridEl) return;
    const dayMap = monthDays instanceof Map ? monthDays : new Map();
    const cells = [];
    for (let i = 0; i < lead; i += 1) cells.push('<span class="cal-pad" aria-hidden="true"></span>');
    for (let d = 1; d <= dim; d += 1) {
      const iso = `${mk}-${pad2(d)}`;
      if (iso > today) {
        cells.push(`<span class="cal-cell is-future" aria-label="${esc(formatDayTitle(iso))}"><span class="cal-num">${d}</span></span>`);
        continue;
      }
      const day = dayMap.get(iso);
      const status = statusFor(ctx, day, selectedKey, iso);
      const typeInfo = dayTypeMeta(ctx, day, iso);
      const label = cellLabel(iso, status, day, typeInfo);
      const showMark = ctx.showDayType !== false && typeInfo.changed;
      const mark = showMark ? '<span class="cal-mark" aria-hidden="true"></span>' : '';
      const cls = `cal-cell${iso === today ? ' is-today' : ''}${showMark ? ' has-type-mark' : ''}`;
      const attrs = `data-date="${iso}" data-status="${status}" data-day-type="${esc(typeInfo.effective)}"${showMark ? ' data-type-changed="true"' : ''}`;
      cells.push(`<button type="button" class="${cls}" ${attrs} aria-label="${esc(label)}">${mark}<span class="cal-num">${d}</span></button>`);
    }
    gridEl.innerHTML = cells.join('');
    renderLegend();
  }

  function renderHabit() {
    if (!habitEl) return;
    const rows = ctx.scoredItems;
    if (!rows.length) {
      habitEl.innerHTML = '<p class="empty-note">No scored items configured.</p>';
      return;
    }
    const dates = rangeISO(stripFrom, stripTo);
    const map = stripDays instanceof Map ? stripDays : new Map();
    const parts = ['<div class="habit-table" role="table" aria-label="Last 30 days by item">'];
    parts.push('<span class="habit-corner" aria-hidden="true">Item</span>');
    for (const d of dates) {
      parts.push(`<span class="habit-daynum${d === today ? ' is-today' : ''}" aria-hidden="true">${parseISO(d).getDate()}</span>`);
    }
    for (const item of rows) {
      parts.push(`<span class="habit-label" role="rowheader" title="${esc(item.label)}">${esc(item.label)}</span>`);
      for (const d of dates) {
        const active = isItemActive(item, d);
        const day = map.get(d);
        const typeId = typeForDay(ctx, day, d);
        let status;
        if (!active) status = 'inactive';
        else if (day && day.scores && day.scores[item.id] && typeof day.scores[item.id].status === 'string') status = normalizeStatus(day.scores[item.id].status);
        else status = ctx.isOffForType(item, typeId) ? 'off' : 'none';
        const label = `${formatLong(d)} — ${item.label}: ${restOrStatusWord(item, day, status)}`;
        parts.push(`<button type="button" class="hcell${d === today ? ' is-today' : ''}" data-date="${d}" data-status="${status}" aria-label="${esc(label)}" title="${esc(label)}"></button>`);
      }
    }
    parts.push('</div>');
    habitEl.innerHTML = parts.join('');
    scrollHabitToLatest();
  }

  function updateHabitFade(scroller) {
    const wrap = scroller && scroller.closest ? scroller.closest('.habit-wrap') : null;
    if (wrap) wrap.classList.toggle('can-scroll-left', scroller.scrollLeft > 2);
  }

  // The strip always opens on the most recent day; older history sits to the left.
  function scrollHabitToLatest() {
    const scroller = screenEl.querySelector('.habit-scroll');
    if (!scroller) return;
    scroller.scrollLeft = scroller.scrollWidth;
    updateHabitFade(scroller);
  }

  function onScroll(ev) {
    const t = ev.target;
    if (t && t.classList && t.classList.contains('habit-scroll')) updateHabitFade(t);
  }

  function onClick(ev) {
    const target = ev.target.closest('[data-action], .cal-cell[data-date], .hcell[data-date]');
    if (!target || !screenEl.contains(target)) return;
    const action = target.dataset.action;

    if (action === 'prev-month') {
      location.hash = `#/calendar/${addMonths(y, m, -1)}`;
      return;
    }
    if (action === 'next-month') {
      const next = addMonths(y, m, 1);
      if (next <= currentMonthKey()) location.hash = `#/calendar/${next}`;
      return;
    }
    if (action === 'select-item') {
      const key = target.dataset.key;
      if (!validKeys.has(key) || key === selectedKey) return;
      selectedKey = key;
      writeSelection(key);
      chipRowEl.querySelectorAll('.filter-chip').forEach((chip) => {
        chip.setAttribute('aria-pressed', String(chip.dataset.key === selectedKey));
      });
      renderGrid();
      return;
    }
    const date = target.dataset.date;
    if (date) location.hash = `#/today/${date}`;
  }

  screenEl.addEventListener('click', onClick);
  screenEl.addEventListener('scroll', onScroll, true);

  renderGrid();
  renderHabit();

  // Bring a persisted selection into view when the chip row overflows.
  const activeChip = chipRowEl.querySelector('.filter-chip[aria-pressed="true"]');
  if (activeChip && typeof activeChip.scrollIntoView === 'function') {
    const rowWidth = chipRowEl.clientWidth;
    const chipLeft = activeChip.offsetLeft - chipRowEl.offsetLeft;
    if (chipLeft + activeChip.offsetWidth > rowWidth || chipLeft < 0) {
      chipRowEl.scrollLeft = Math.max(0, chipLeft - (rowWidth - activeChip.offsetWidth) / 2);
    }
  }

  // ---------- data ----------

  function onFail() {
    if (!alive) return;
    failures += 1;
    if (failures >= 2) showNotice();
  }

  const monthReq = api.getRange(firstISO, gridTo).then((res) => {
    if (!alive) return;
    monthDays = mapDays(res);
    cacheMonth(mk, monthDays);
    renderGrid();
  }).catch(onFail);

  const stripPromise = api.getRange(stripFrom, stripTo).then((res) => {
    if (!alive) return;
    stripDays = mapDays(res);
    stripCache = { today, days: stripDays };
    renderHabit();
  }).catch(onFail);

  // Keep a reference so linters don't flag unused promises; failure is handled above.
  void Promise.allSettled([monthReq, stripPromise]);

  return function cleanup() {
    alive = false;
  };
}
