// Today / check-in screen. Optimised for speed, one thumb, autosave.
// Includes "Close day" (night check-in) with confirm sheet and reopen.

import {
  api,
  subscribeQueue,
  enqueue,
  getQueued,
  queueSize,
  flushQueue,
  loadDayCache,
  saveDayCache,
  isOffline,
  announceSynced,
  userKey,
  clearLaterWeekDayCaches,
} from './api.js';
import { esc, valuesEqual } from './util.js';
import { todayISO, addDaysISO, weekdayName, formatDayTitle, nowHM } from './dates.js';
import { ICON } from './icons.js';
import { invalidateCalendarCaches } from './calendar.js';
import { resetInsightsCache } from './insights.js';
import {
  groupBySection,
  isItemActive,
  isValuePresent,
  normalizeStatus,
  pctText,
  dayOffLabel,
  isDayOffOn,
} from './status.js';

function readCollapsed() {
  try {
    const key = userKey('collapsed.v1');
    if (!key) return {};
    const parsed = JSON.parse(localStorage.getItem(key) || '{}');
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function writeCollapsed(value) {
  try {
    const key = userKey('collapsed.v1');
    if (key) localStorage.setItem(key, JSON.stringify(value));
  } catch { /* ignore quota errors */ }
}

function dotHtml(state) {
  return `<span class="dot" data-state="${state}"></span>`;
}

function overallInner(status, score) {
  if (status === 'in_progress') {
    const value = typeof score === 'number' ? ` · ${pctText(score)}` : '';
    return `${dotHtml('in_progress')}<span class="chip-cap chip-cap-strong">In progress</span>${value ? `<span class="chip-num">${esc(value)}</span>` : ''}`;
  }
  const text = status === 'none' || score == null ? '–' : pctText(score);
  return `${dotHtml(status)}<span class="chip-num">${esc(text)}</span><span class="chip-cap">Overall</span>`;
}

function boolState(value) {
  if (value === true) return 'done';
  if (value === false) return 'missed';
  return 'unset';
}

function boolStateWord(state) {
  if (state === 'done') return 'done';
  if (state === 'missed') return 'missed';
  if (state === 'rest') return 'Rest day';
  return 'not logged';
}

function weeklyInfoFor(item, weekly) {
  if (!item || item.type !== 'bool' || !weekly) return null;
  const info = weekly[item.id];
  if (!info || typeof info !== 'object') return null;
  return info;
}

function weeklyHintText(item, weekly) {
  const info = weeklyInfoFor(item, weekly);
  if (!info || typeof info.done !== 'number' || typeof info.target !== 'number') return '';
  return `${info.done} of ${info.target} this week`;
}

const GLYPH_UNSET = '<svg class="ic switch-glyph glyph-unset" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M6.5 12h11"/></svg>';
const GLYPH_DONE = '<svg class="ic switch-glyph glyph-done" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M5 12.5l4.5 4.5L19 7"/></svg>';
const GLYPH_MISSED = '<svg class="ic switch-glyph glyph-missed" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/></svg>';
const GLYPH_REST = '<svg class="ic switch-glyph glyph-rest" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M6.5 12h11"/></svg>';

function overrideTarget(override) {
  if (!override) return null;
  if (typeof override.target === 'string') return override.target;
  const greenMax = override.rule && override.rule.green_max;
  return typeof greenMax === 'string' ? greenMax : null;
}

function typeOverrideFor(item, env) {
  if (!env || !env.ctx) return { off: false, override: null, source: null };
  const typeId = env.typeId || env.ctx.defaultDayType(env.date);
  return env.ctx.resolveOverride(item, typeId);
}

function timeHint(item, env) {
  const bits = [];
  const resolved = typeOverrideFor(item, env);
  const override = resolved.override;
  const note = (override && typeof override.note === 'string' && override.note) || item.note;
  if (note) bits.push(String(note));
  const wTarget = overrideTarget(override);
  if (wTarget) {
    // When the weekend override is in use (default day off, or via the
    // "weekend" token), say "day-off target"; direct day-type targets say
    // "target". People whose config hides the day-type control keep the
    // original "weekend target" wording.
    let wording = 'target';
    if (resolved.source === 'weekend') {
      wording = env && env.ctx && env.ctx.showDayType === false ? 'weekend target' : 'day-off target';
    }
    bits.push(`${wording} ${wTarget}`);
  } else if (item.target && typeof item.target === 'string') {
    bits.push(`target ${item.target}`);
  }
  return bits.join(' · ');
}

function scaleHint(item, env) {
  const override = typeOverrideFor(item, env).override;
  const src = override || item;
  if (src.low_label && src.high_label) return `${src.low_label} → ${src.high_label}`;
  return '';
}

function labelBlock(item, { forId = '', hint = '', hintRole = '' } = {}) {
  const cls = 'item-label';
  const labelTag = forId
    ? `<label class="${cls}" for="${esc(forId)}">${esc(item.label)}</label>`
    : `<span class="${cls}">${esc(item.label)}</span>`;
  const roleAttr = hintRole ? ` data-role="${esc(hintRole)}"` : '';
  const showHint = Boolean(hint || hintRole);
  const hintHtml = showHint
    ? `<span class="item-hint"${roleAttr}${hint ? '' : ' hidden'}>${esc(hint)}</span>`
    : '';
  return `<span class="item-label-block">${labelTag}${hintHtml}</span>`;
}

function buildItem(item, value, env = {}) {
  const id = item.id;
  switch (item.type) {
    case 'bool': {
      // Tri-state: unset (no value) → done (true) → missed (false) → unset.
      // Weekly-target items whose score is rest show the third state neutrally.
      const entry = env && env.scores && env.scores[id];
      const status = entry ? normalizeStatus(entry.status) : 'none';
      const state = status === 'rest' ? 'rest' : boolState(value);
      const hint = weeklyHintText(item, env && env.weekly);
      const hintRole = weeklyInfoFor(item, env && env.weekly) || hint || item.weekly_target != null ? 'weekly-hint' : '';
      return `<div class="item" data-type="bool" data-item="${esc(id)}">
        <div class="item-row">
          ${labelBlock(item, { hint, hintRole })}
          <button type="button" class="switch" data-state="${state}" aria-label="${esc(item.label)}: ${boolStateWord(state)}" data-action="toggle-bool">
            <span class="switch-track"><span class="switch-knob">${GLYPH_UNSET}${GLYPH_DONE}${GLYPH_MISSED}${GLYPH_REST}</span></span>
          </button>
        </div>
      </div>`;
    }

    case 'time': {
      const v = typeof value === 'string' ? value.slice(0, 5) : '';
      const inputId = `in-${id}`;
      const showNow = id !== 'bedtime';
      const hint = timeHint(item, env);
      return `<div class="item" data-type="time" data-item="${esc(id)}">
        <div class="item-row">
          ${labelBlock(item, { forId: inputId, hint })}
          <div class="time-controls">
            <input class="time-input${v ? ' has-value' : ''}" type="time" id="${esc(inputId)}" value="${esc(v)}" data-input="time" aria-label="${esc(item.label)}" autocomplete="off">
            ${showNow ? `<button type="button" class="now-btn" data-action="now" aria-label="Set ${esc(item.label)} to now">Now</button>` : ''}
          </div>
        </div>
      </div>`;
    }

    case 'checklist': {
      const obj = value && typeof value === 'object' ? value : {};
      const opts = item.options || [];
      const count = opts.filter((o) => obj[o.id] === true).length;
      const offLabel = dayOffLabel(item);
      const dayOff = offLabel ? isDayOffOn(item, value) : false;
      const countText = `${count}/${opts.length}`;
      const metaHtml = `<span class="item-meta${dayOff ? ' is-hidden' : ''}" data-role="meta"${dayOff ? ' aria-hidden="true"' : ''}>${esc(countText)}</span>`;
      const headTools = offLabel
        ? `<span class="item-head-tools">
            ${metaHtml}
            <button type="button" class="day-off-toggle" data-action="toggle-day-off" data-role="day-off-toggle" aria-pressed="${dayOff}" aria-label="${esc(item.label)}: ${esc(offLabel)}">
              <span class="day-off-icon" aria-hidden="true"><span class="day-off-dot"></span>${ICON.check}</span>
              <span class="day-off-label">${esc(offLabel)}</span>
            </button>
          </span>`
        : `<span class="item-meta" data-role="meta">${esc(countText)}</span>`;
      return `<div class="item item-stack${dayOff ? ' is-day-off' : ''}" data-type="checklist" data-item="${esc(id)}">
        <div class="item-row item-row-head">
          ${labelBlock(item)}
          ${headTools}
        </div>
        <div class="chips${dayOff ? ' is-disabled' : ''}" role="group" aria-label="${esc(item.label)}">
          ${opts.map((o) => `<button type="button" class="chip" data-action="toggle-chip" data-option="${esc(o.id)}" aria-pressed="${obj[o.id] === true}"${dayOff ? ' disabled' : ''}>${esc(o.label)}</button>`).join('')}
        </div>
      </div>`;
    }

    case 'meal_levels': {
      const obj = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
      const meals = item.meals || [];
      const levels = item.levels || [];
      return `<div class="item item-stack" data-type="meal_levels" data-item="${esc(id)}">
        <div class="item-row item-row-head">${labelBlock(item)}</div>
        <div class="meal-list">
          ${meals.map((meal) => {
            const raw = obj[meal.id];
            const current = typeof raw === 'string' && levels.some((l) => l.id === raw) ? raw : null;
            return `<div class="meal-row" data-meal="${esc(meal.id)}">
              <span class="meal-label">${esc(meal.label)}</span>
              <div class="seg seg-level" role="group" aria-label="${esc(item.label)} – ${esc(meal.label)}">
                ${levels.map((l, i) => `<button type="button" class="level-btn" data-action="set-level" data-meal="${esc(meal.id)}" data-level="${esc(l.id)}" data-level-index="${i}" aria-pressed="${current === l.id}">${esc(l.label)}</button>`).join('')}
              </div>
            </div>`;
          }).join('')}
        </div>
      </div>`;
    }

    case 'choice': {
      const opts = item.options || [];
      return `<div class="item" data-type="choice" data-item="${esc(id)}">
        <div class="item-row">
          ${labelBlock(item)}
          <div class="seg seg-choice" role="group" aria-label="${esc(item.label)}">
            ${opts.map((o) => `<button type="button" data-action="set-choice" data-option="${esc(o.id)}" aria-pressed="${value === o.id}">${esc(o.label)}</button>`).join('')}
          </div>
        </div>
      </div>`;
    }

    case 'scale': {
      const v = typeof value === 'number' ? value : null;
      const min = item.min ?? 1;
      const max = item.max ?? 5;
      const nums = [];
      for (let n = min; n <= max; n += 1) nums.push(n);
      return `<div class="item" data-type="scale" data-item="${esc(id)}">
        <div class="item-row">
          ${labelBlock(item, { hint: scaleHint(item, env) })}
          <div class="scale" role="radiogroup" aria-label="${esc(item.label)}">
            ${nums.map((n) => `<button type="button" class="scale-dot" role="radio" aria-checked="${v === n}" data-action="set-scale" data-value="${n}" aria-label="${n} out of ${max}">${n}</button>`).join('')}
          </div>
        </div>
      </div>`;
    }

    case 'text': {
      const inputId = `in-${id}`;
      return `<div class="item item-stack" data-type="text" data-item="${esc(id)}">
        <div class="item-row item-row-head">
          <label class="item-label" for="${esc(inputId)}">${esc(item.label)}</label>
        </div>
        <textarea class="text-input" id="${esc(inputId)}" rows="2" placeholder="Anything worth remembering…" data-input="text">${esc(typeof value === 'string' ? value : '')}</textarea>
      </div>`;
    }

    default:
      return '';
  }
}

export function renderToday(root, { date, ctx }) {
  const today = todayISO();
  const isLatest = date >= today;
  const personName = ctx.multi && ctx.user && ctx.user.name ? ctx.user.name : null;
  const itemsById = new Map(ctx.items.map((it) => [it.id, it]));
  const defaultDayType = typeof ctx.defaultDayType === 'function' ? ctx.defaultDayType(date) : (ctx.isWeekend(date) ? 'off' : 'work');

  // Active items (expected + effective-type "off") are recomputed whenever the
  // day type changes; the layout below is (re)built by rebuildDayTypeUi().
  let activeItems = [];
  let expectedItems = [];
  let groups = [];
  let env = { date, ctx, typeId: defaultDayType, weekly: {}, scores: {} };

  const cached = loadDayCache(date);
  const baseDay = cached || {
    date,
    values: {},
    scores: {},
    overall: { status: 'none', score: null },
    updated_at: null,
    closed: false,
    day_type: defaultDayType,
    day_type_set: false,
  };

  const baseType = typeof baseDay.day_type === 'string' ? baseDay.day_type : defaultDayType;
  const s = {
    alive: true,
    seq: 0,
    date,
    ctx,
    itemsById,
    dayTypeDefault: defaultDayType,
    dayType: baseType,
    dayTypeSet: Boolean(baseDay.day_type_set),
    values: { ...(baseDay.values || {}) },
    scores: baseDay.scores || {},
    weekly: baseDay.weekly && typeof baseDay.weekly === 'object' ? baseDay.weekly : {},
    overall: baseDay.overall || { status: 'none', score: null },
    updatedAt: baseDay.updated_at || null,
    closed: Boolean(baseDay.closed),
    pending: {},
    pendingClosed: undefined,
    pendingDayType: undefined,
    inFlight: false,
    timer: 0,
    status: 'idle',
    collapsed: readCollapsed(),
  };

  // Overlay any unsynced offline edits on top of cached/server values.
  const queuedAtStart = getQueued(date);
  if (queuedAtStart) {
    for (const [k, v] of Object.entries(queuedAtStart.values)) {
      if (v === null) delete s.values[k];
      else s.values[k] = v;
    }
    if (typeof queuedAtStart.closed === 'boolean') s.closed = queuedAtStart.closed;
    if (Object.prototype.hasOwnProperty.call(queuedAtStart, 'day_type')) {
      const qdt = queuedAtStart.day_type;
      s.dayType = typeof qdt === 'string' ? qdt : defaultDayType;
      s.dayTypeSet = typeof qdt === 'string';
    }
  }

  const initialOverallStatus = normalizeStatus(s.overall && s.overall.status);
  const initialScore = typeof (s.overall && s.overall.score) === 'number' ? s.overall.score : null;

  const dotFor = (item) => {
    if (item.scored) {
      if (isDayOffOn(item, s.values[item.id])) return 'rest';
      const st = normalizeStatus(s.scores && s.scores[item.id] && s.scores[item.id].status);
      if (dayOffLabel(item) && st === 'rest') return 'none';
      return st === 'inactive' || st === 'off' ? 'none' : st;
    }
    return isValuePresent(item, s.values[item.id]) ? 'logged' : 'none';
  };

  // Off items are never scored, so their row dots only show whether something
  // optional was logged.
  const offDotFor = (item) => (isValuePresent(item, s.values[item.id]) ? 'logged' : 'none');

  const sectionHtml = (group) => {
    const collapsed = s.collapsed[group.id] === true;
    const hasActions = group.items.some((it) => it.type === 'bool' || it.type === 'checklist');
    const offHtml = group.offItems.length
      ? `<div class="off-row" data-off-row="${esc(group.id)}" data-expanded="false">
          <button type="button" class="off-toggle" data-action="toggle-off" aria-expanded="false" aria-controls="off-body-${esc(group.id)}" aria-label="Not expected today: ${esc(group.offItems.map((it) => it.label).join(', '))}">
            <span class="off-chevron" aria-hidden="true">${ICON.chevronRight}</span>
            <span class="off-title">Not expected today</span>
            <span class="off-dots" aria-hidden="true">${group.offItems.map((it) => dotHtml(offDotFor(it))).join('')}</span>
          </button>
          <div class="off-body" id="off-body-${esc(group.id)}" hidden>
            ${group.offItems.map((it) => buildItem(it, s.values[it.id], env)).join('')}
          </div>
        </div>`
      : '';
    return `<section class="card section" data-section="${esc(group.id)}" data-collapsed="${collapsed}">
      <div class="section-head">
        <button type="button" class="section-toggle" data-action="toggle-section" aria-expanded="${!collapsed}" aria-controls="body-${esc(group.id)}">
          ${ICON.chevronDown}
          <span class="section-title">${esc(group.title)}</span>
          <span class="section-dots" aria-hidden="true">${group.items.map((it) => dotHtml(dotFor(it))).join('')}</span>
        </button>
        ${hasActions ? `<button type="button" class="all-done-btn" data-action="all-done" aria-label="Mark all items in ${esc(group.title)} done"><span>All done</span>${ICON.check}</button>` : ''}
      </div>
      <div class="section-body" id="body-${esc(group.id)}">
        ${group.items.map((it) => buildItem(it, s.values[it.id], env)).join('')}
        ${offHtml}
      </div>
    </section>`;
  };

  const eyebrowText = personName ? `${personName} · ${weekdayName(date)}` : weekdayName(date);
  const eyebrowRow = `<span class="eyebrow${personName ? ' has-person' : ''}">${esc(eyebrowText)}</span><span class="day-tag-slot" data-role="day-tag"></span>${isLatest ? '' : '<button type="button" class="go-today" data-action="go-today">Back to today</button>'}`;

  root.innerHTML = `<section class="screen today-screen">
    <header class="card day-header">
      <div class="day-top">
        <button type="button" class="icon-btn" data-action="prev-day" aria-label="Previous day">${ICON.chevronLeft}</button>
        <div class="day-title">
          <div class="eyebrow-row">${eyebrowRow}</div>
          <h1>${esc(formatDayTitle(date))}</h1>
        </div>
        <button type="button" class="icon-btn" data-action="next-day" aria-label="Next day" ${isLatest ? 'disabled' : ''}>${ICON.chevronRight}</button>
      </div>
      <div class="day-meta">
        <span class="overall-chip" data-role="overall" data-status="${initialOverallStatus}">${overallInner(initialOverallStatus, initialScore)}</span>
        <span class="save-status" data-role="save" data-state="idle" aria-live="polite"><span class="save-dot" aria-hidden="true"></span><span data-role="save-text"></span></span>
      </div>
      ${ctx.showDayType ? `<div class="day-type-row">
        <span class="day-type-label">Day type</span>
        <button type="button" class="day-type-btn" data-action="open-type-sheet" aria-haspopup="dialog" aria-label="Day type: ${esc(ctx.dayTypeLabel(s.dayType))}">
          <span class="day-type-mark" data-role="day-type-mark" aria-hidden="true" hidden></span>
          <span class="day-type-value" data-role="day-type-text">${esc(ctx.dayTypeLabel(s.dayType))}</span>
          <span class="day-type-caret" aria-hidden="true">${ICON.chevronDown}</span>
        </button>
      </div>` : ''}
    </header>
    <div class="sections" data-role="sections"></div>
    <section class="card close-card" data-role="close-card" data-closed="false" aria-label="Close day"></section>
  </section>`;

  const screenEl = root.firstElementChild;
  let itemEls = new Map();
  let sectionEls = new Map();
  const sectionsEl = screenEl.querySelector('[data-role="sections"]');
  const saveEl = screenEl.querySelector('[data-role="save"]');
  const saveTextEl = screenEl.querySelector('[data-role="save-text"]');
  const overallEl = screenEl.querySelector('[data-role="overall"]');
  const closeCardEl = screenEl.querySelector('[data-role="close-card"]');
  const dayTagEl = screenEl.querySelector('[data-role="day-tag"]');
  const typeBtnEl = screenEl.querySelector('.day-type-btn');
  const typeTextEl = screenEl.querySelector('[data-role="day-type-text"]');
  const typeMarkEl = screenEl.querySelector('[data-role="day-type-mark"]');
  // The sheet is mounted on <body> so position: fixed is always viewport-relative
  // (the screen enter animation uses transform, which would trap fixed children).
  const sheetEl = document.createElement('div');
  sheetEl.className = 'sheet-layer';
  sheetEl.dataset.role = 'sheet';
  sheetEl.hidden = true;
  document.body.appendChild(sheetEl);
  let sheetOpen = false;
  let sheetMode = null; // 'close' | 'type'
  let lastSheetTrigger = null;

  // ---------- layout (recomputed when the effective day type changes) ----------

  function computeLayout() {
    activeItems = ctx.items.filter((it) => isItemActive(it, date));
    env = { date, ctx, typeId: s.dayType, weekly: s.weekly, scores: s.scores };
    const offHere = (it) => ctx.isOffForType(it, s.dayType);
    expectedItems = activeItems.filter((it) => !offHere(it));
    groups = groupBySection(activeItems)
      .map((group) => {
        const offItems = group.items.filter(offHere);
        const expected = group.items.filter((it) => !offHere(it));
        return { ...group, items: expected, offItems };
      })
      .filter((group) => group.items.length > 0 || group.offItems.length > 0);
  }

  function renderSections() {
    if (!sectionsEl) return;
    sectionsEl.innerHTML = groups.length
      ? groups.map(sectionHtml).join('')
      : '<div class="card card-pad"><p class="empty-note">No items are active on this day.</p></div>';
    itemEls = new Map();
    sectionsEl.querySelectorAll('.item').forEach((el) => itemEls.set(el.dataset.item, el));
    sectionEls = new Map();
    sectionsEl.querySelectorAll('.section').forEach((el) => sectionEls.set(el.dataset.section, el));
    refreshAllDone();
  }

  function refreshDayTypeUi() {
    if (!typeTextEl) return;
    const label = ctx.dayTypeLabel(s.dayType);
    if (typeTextEl.textContent !== label) typeTextEl.textContent = label;
    if (typeBtnEl) {
      typeBtnEl.classList.toggle('has-explicit', s.dayTypeSet);
      typeBtnEl.setAttribute('aria-label', `Day type: ${label}${s.dayTypeSet ? ' (custom)' : ''}. Change day type`);
    }
    if (typeMarkEl) typeMarkEl.hidden = !s.dayTypeSet;
  }

  const hasWeeklyTargets = ctx.items.some((it) => it.weekly_target != null);

  // v2.3: earlier-day edits can change later days' weekly colours; drop any
  // cached day/calendar/insights data that could now be stale.
  function invalidateWeekDependentCaches() {
    if (!hasWeeklyTargets) return;
    try { clearLaterWeekDayCaches(s.date); } catch { /* ignore */ }
    try { invalidateCalendarCaches(); } catch { /* ignore */ }
    try { resetInsightsCache(); } catch { /* ignore */ }
  }

  function boolDisplayState(item, value) {
    const entry = s.scores && s.scores[item.id];
    if (entry && normalizeStatus(entry.status) === 'rest') return 'rest';
    return boolState(value);
  }

  function updateWeeklyHints() {
    for (const item of activeItems) {
      const el = itemEls.get(item.id);
      if (!el) continue;
      const span = el.querySelector('[data-role="weekly-hint"]');
      if (!span) continue;
      const text = weeklyHintText(item, s.weekly);
      if (span.textContent !== text) span.textContent = text;
      span.hidden = !text;
    }
  }

  // Rebuild everything derived from the effective day type: off rows, hints,
  // section dots, "All done" buttons, the close card and the header control.
  function rebuildDayTypeUi() {
    computeLayout();
    renderSections();
    refreshDayTypeUi();
    refreshCloseCard();
  }

  // ---------- rendering helpers ----------

  function saveLabel(kind) {
    if (kind === 'saving') return 'Saving…';
    if (kind === 'saved') return 'Saved';
    if (kind === 'offline') {
      const unsynced = queueSize() > 0 || Object.keys(s.pending).length > 0 || s.pendingClosed !== undefined || s.pendingDayType !== undefined || s.inFlight;
      return unsynced ? 'Offline – will sync' : 'Offline';
    }
    return '';
  }

  function setStatus(kind) {
    s.status = kind;
    if (!s.alive || !saveEl) return;
    if (saveEl.dataset.state !== kind) saveEl.dataset.state = kind;
    const text = saveLabel(kind);
    if (saveTextEl && saveTextEl.textContent !== text) saveTextEl.textContent = text;
  }

  function closeCardInner() {
    if (s.closed) {
      return `<div class="closed-row">
        <div class="closed-copy">
          <p class="closed-title"><span class="closed-check" aria-hidden="true">${ICON.check}</span><span>Day closed</span></p>
          <p class="close-sub">Untouched scored items were marked missed. You can still edit values above.</p>
        </div>
        <button type="button" class="reopen-btn" data-action="reopen-day">Reopen</button>
      </div>`;
    }
    return `<p class="eyebrow">Night check-in</p>
      <h2 class="close-title">Done for the day?</h2>
      <p class="close-sub">Closing the day marks any scored items you left untouched as missed.</p>
      <button type="button" class="close-btn btn-primary" data-action="open-close-sheet">Close day</button>`;
  }

  function refreshCloseCard() {
    if (dayTagEl) {
      if (s.closed) dayTagEl.innerHTML = '<span class="today-tag is-closed">Closed</span>';
      else if (isLatest) dayTagEl.innerHTML = '<span class="today-tag">Today</span>';
      else dayTagEl.innerHTML = '';
    }
    if (!closeCardEl) return;
    closeCardEl.dataset.closed = String(s.closed);
    closeCardEl.innerHTML = closeCardInner();
    if (sheetOpen && sheetMode === 'close') closeSheet({ restoreFocus: false });
  }

  function refreshScores() {
    env.weekly = s.weekly;
    env.scores = s.scores;
    if (overallEl) {
      const st = normalizeStatus(s.overall && s.overall.status);
      const score = typeof (s.overall && s.overall.score) === 'number' ? s.overall.score : null;
      if (overallEl.dataset.status !== st) overallEl.dataset.status = st;
      const html = overallInner(st, score);
      if (overallEl.dataset.html !== html) {
        overallEl.innerHTML = html;
        overallEl.dataset.html = html;
      }
    }
    refreshAllDots();
    refreshAllDone();
    syncAllControls();
    updateWeeklyHints();
    refreshCloseCard();
    refreshDayTypeUi();
  }

  function refreshAllDots() {
    for (const group of groups) {
      const sec = sectionEls.get(group.id);
      if (!sec) continue;
      const holder = sec.querySelector('.section-dots');
      if (holder) holder.innerHTML = group.items.map((it) => dotHtml(dotFor(it))).join('');
      const offHolder = sec.querySelector('.off-dots');
      if (offHolder) offHolder.innerHTML = group.offItems.map((it) => dotHtml(offDotFor(it))).join('');
    }
  }

  function isChecklistComplete(item) {
    const opts = item.options || [];
    if (!opts.length) return true;
    const cur = s.values[item.id];
    return typeof cur === 'object' && cur !== null && opts.every((o) => cur[o.id] === true);
  }

  function refreshAllDone() {
    for (const group of groups) {
      // A checklist marked day off is skipped by "All done" while it is on.
      const actionable = group.items.filter((it) => (
        it.type === 'bool'
        || (it.type === 'checklist' && !isDayOffOn(it, s.values[it.id]))
      ));
      if (!actionable.length) continue;
      const done = actionable.every((it) => (it.type === 'bool' ? s.values[it.id] === true : isChecklistComplete(it)));
      const sec = sectionEls.get(group.id);
      const btn = sec && sec.querySelector('.all-done-btn');
      if (btn) btn.classList.toggle('is-done', done);
    }
  }

  function syncControl(item, value) {
    const el = itemEls.get(item.id);
    if (!el) return;
    switch (item.type) {
      case 'bool': {
        const btn = el.querySelector('.switch');
        if (!btn) break;
        const state = boolDisplayState(item, value);
        btn.dataset.state = state;
        btn.setAttribute('aria-label', `${item.label}: ${boolStateWord(state)}`);
        break;
      }
      case 'time': {
        const input = el.querySelector('.time-input');
        if (!input) break;
        const v = typeof value === 'string' ? value.slice(0, 5) : '';
        if (input.value !== v) input.value = v;
        input.classList.toggle('has-value', v !== '');
        break;
      }
      case 'checklist': {
        const obj = value && typeof value === 'object' ? value : {};
        const opts = item.options || [];
        const offLabel = dayOffLabel(item);
        const dayOff = offLabel ? isDayOffOn(item, value) : false;
        let count = 0;
        el.classList.toggle('is-day-off', dayOff);
        const chips = el.querySelector('.chips');
        if (chips) chips.classList.toggle('is-disabled', dayOff);
        el.querySelectorAll('.chip').forEach((btn) => {
          const on = obj[btn.dataset.option] === true;
          if (on) count += 1;
          btn.setAttribute('aria-pressed', String(on));
          btn.disabled = dayOff;
        });
        const meta = el.querySelector('[data-role="meta"]');
        if (meta) {
          meta.textContent = `${count}/${opts.length}`;
          meta.classList.toggle('is-hidden', dayOff);
          if (dayOff) meta.setAttribute('aria-hidden', 'true');
          else meta.removeAttribute('aria-hidden');
        }
        const toggle = el.querySelector('[data-role="day-off-toggle"]');
        if (toggle) toggle.setAttribute('aria-pressed', String(dayOff));
        break;
      }
      case 'meal_levels': {
        const obj = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
        const levels = item.levels || [];
        el.querySelectorAll('.level-btn').forEach((btn) => {
          const raw = obj[btn.dataset.meal];
          const current = typeof raw === 'string' && levels.some((l) => l.id === raw) ? raw : null;
          btn.setAttribute('aria-pressed', String(current === btn.dataset.level));
        });
        break;
      }
      case 'choice': {
        el.querySelectorAll('.seg-choice button').forEach((btn) => {
          btn.setAttribute('aria-pressed', String(value === btn.dataset.option));
        });
        break;
      }
      case 'scale': {
        el.querySelectorAll('.scale-dot').forEach((btn) => {
          btn.setAttribute('aria-checked', String(value === Number(btn.dataset.value)));
        });
        break;
      }
      case 'text': {
        const input = el.querySelector('.text-input');
        if (!input || document.activeElement === input) break;
        const v = typeof value === 'string' ? value : '';
        if (input.value !== v) input.value = v;
        break;
      }
      default:
        break;
    }
  }

  function syncAllControls() {
    for (const item of activeItems) syncControl(item, s.values[item.id]);
  }

  function applyServerValues(serverValues) {
    const merged = { ...(serverValues || {}) };
    for (const [k, v] of Object.entries(s.pending)) {
      if (v === null) delete merged[k];
      else merged[k] = v;
    }
    if (valuesEqual(merged, s.values)) return;
    s.values = merged;
    syncAllControls();
    refreshAllDots();
    refreshAllDone();
  }

  // Apply scores / overall / closed / day type from a day response. Optimistic
  // local changes always win until their own PUT settles; missing day_type
  // fields (older servers) fall back to the weekday default.
  function applyDayMeta(res) {
    s.scores = (res && res.scores) || {};
    if (res && res.weekly && typeof res.weekly === 'object') s.weekly = res.weekly;
    s.overall = (res && res.overall) || { status: 'none', score: null };
    if (res && res.updated_at) s.updatedAt = res.updated_at;
    if (s.pendingClosed !== undefined) s.closed = s.pendingClosed;
    else s.closed = Boolean(res && res.closed);
    if (s.pendingDayType !== undefined) {
      s.dayType = s.pendingDayType === null ? s.dayTypeDefault : s.pendingDayType;
      s.dayTypeSet = s.pendingDayType !== null;
    } else {
      s.dayType = res && typeof res.day_type === 'string' ? res.day_type : s.dayTypeDefault;
      s.dayTypeSet = Boolean(res && res.day_type_set);
    }
  }

  // ---------- confirm sheet ----------

  function buildSheetHtml() {
    // Close-day sheet only concerns scored items expected on this date;
    // weekend "off" items are never listed as missed. Weekly-target items
    // with a rest day available are called out separately as rest days.
    const untouched = expectedItems.filter((it) => (
      it.scored
      && !isValuePresent(it, s.values[it.id])
      && !isDayOffOn(it, s.values[it.id])
    ));
    const missed = [];
    const restItems = [];
    for (const it of untouched) {
      const info = it.type === 'bool' && s.weekly ? s.weekly[it.id] : null;
      if (info && typeof info.rests_left === 'number' && info.rests_left >= 1) restItems.push({ it, info });
      else missed.push(it);
    }
    const title = `Close ${formatDayTitle(s.date)}?`;
    const blocks = [];
    if (missed.length) {
      blocks.push(`<p class="sheet-text">These scored items are still untouched. Closing the day will mark them missed:</p>
        <ul class="sheet-list">${missed.map((it) => `<li class="sheet-item">${dotHtml('none')}<span>${esc(it.label)}</span></li>`).join('')}</ul>`);
    }
    if (restItems.length) {
      blocks.push(`<p class="sheet-text sheet-rest-text">These weekly items are still untouched and have rest days available. Closing the day will count each as a rest day:</p>
        <ul class="sheet-list sheet-rest-list">${restItems.map(({ it, info }) => `<li class="sheet-item sheet-item-rest" data-status="rest" aria-label="${esc(it.label)}: Rest day, will count as a rest day">${dotHtml('rest')}<span>${esc(it.label)}</span><span class="sheet-rest-note">will count as a rest day${typeof info.done === 'number' && typeof info.target === 'number' ? ` · ${info.done} of ${info.target}` : ''}</span></li>`).join('')}</ul>`);
    }
    const body = blocks.length
      ? blocks.join('')
      : '<p class="sheet-text">Every scored item has a value. Nothing will be marked missed.</p>';
    return `<div class="sheet-scrim" data-action="dismiss-sheet"></div>
      <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title" data-sheet="close">
        <div class="sheet-grab" aria-hidden="true"></div>
        <h2 class="sheet-title" id="sheet-title">${esc(title)}</h2>
        ${body}
        <p class="sheet-note">You can still edit values after closing, and reopen the day at any time.</p>
        <div class="sheet-actions">
          <button type="button" class="sheet-btn sheet-btn-ghost" data-action="dismiss-sheet">Cancel</button>
          <button type="button" class="sheet-btn sheet-btn-primary" data-action="confirm-close">Close day</button>
        </div>
      </div>`;
  }

  function openCloseSheet(trigger) {
    if (!sheetEl || s.closed) return;
    if (sheetOpen) closeSheet({ restoreFocus: false });
    lastSheetTrigger = trigger || null;
    sheetMode = 'close';
    sheetEl.innerHTML = buildSheetHtml();
    sheetEl.hidden = false;
    sheetOpen = true;
    document.body.classList.add('sheet-open');
    const primary = sheetEl.querySelector('.sheet-btn-primary');
    if (primary) primary.focus({ preventScroll: true });
    else return;
    requestAnimationFrame(() => {
      if (sheetOpen) sheetEl.classList.add('is-open');
    });
  }

  // ---------- day-type sheet ----------

  function buildTypeSheetHtml() {
    const optionsHtml = ctx.dayTypes
      .map((t) => {
        const current = t.id === s.dayType;
        return `<button type="button" class="type-option" role="radio" aria-checked="${current}" data-action="pick-type" data-type="${esc(t.id)}" data-current="${current}">
            <span class="type-option-main">
              <span class="type-option-label">${esc(t.label)}</span>
              <span class="type-option-desc">${esc(ctx.dayTypeDescription(t.id))}</span>
            </span>
            <span class="type-check" aria-hidden="true">${ICON.check}</span>
          </button>`;
      })
      .join('');
    const useDefault = s.dayTypeSet
      ? `<button type="button" class="sheet-btn sheet-btn-ghost type-default-btn" data-action="use-default-type">Use default (${esc(ctx.dayTypeLabel(s.dayTypeDefault))})</button>`
      : '';
    return `<div class="sheet-scrim" data-action="dismiss-sheet"></div>
      <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title" data-sheet="type">
        <div class="sheet-grab" aria-hidden="true"></div>
        <h2 class="sheet-title" id="sheet-title">Day type</h2>
        <p class="sheet-text">Choose how ${esc(formatDayTitle(s.date))} is scored.</p>
        <div class="type-options" role="radiogroup" aria-label="Day type">${optionsHtml}</div>
        ${useDefault}
        <div class="sheet-actions sheet-actions-single">
          <button type="button" class="sheet-btn sheet-btn-ghost" data-action="dismiss-sheet">Cancel</button>
        </div>
      </div>`;
  }

  function openTypeSheet(trigger) {
    if (!sheetEl || ctx.showDayType === false) return;
    if (sheetOpen) closeSheet({ restoreFocus: false });
    lastSheetTrigger = trigger || null;
    sheetMode = 'type';
    sheetEl.innerHTML = buildTypeSheetHtml();
    sheetEl.hidden = false;
    sheetOpen = true;
    document.body.classList.add('sheet-open');
    const current = sheetEl.querySelector('.type-option[data-current="true"]') || sheetEl.querySelector('.type-option');
    if (current) current.focus({ preventScroll: true });
  }

  function closeSheet({ restoreFocus = false } = {}) {
    if (!sheetEl || !sheetOpen) return;
    sheetOpen = false;
    sheetMode = null;
    sheetEl.classList.remove('is-open');
    sheetEl.hidden = true;
    sheetEl.innerHTML = '';
    document.body.classList.remove('sheet-open');
    if (restoreFocus && lastSheetTrigger && document.contains(lastSheetTrigger)) {
      lastSheetTrigger.focus({ preventScroll: true });
    }
    lastSheetTrigger = null;
  }

  function focusTypeBtn() {
    if (typeBtnEl && document.contains(typeBtnEl)) typeBtnEl.focus({ preventScroll: true });
  }

  function onSheetClick(ev) {
    const actionEl = ev.target.closest('[data-action]');
    if (!actionEl || !sheetEl.contains(actionEl)) return;
    const action = actionEl.dataset.action;
    if (action === 'dismiss-sheet') {
      closeSheet({ restoreFocus: true });
    } else if (action === 'confirm-close') {
      closeSheet({ restoreFocus: false });
      requestClosed(true);
      const reopen = closeCardEl && closeCardEl.querySelector('.reopen-btn');
      if (reopen) reopen.focus({ preventScroll: true });
    } else if (action === 'pick-type') {
      const typeId = actionEl.dataset.type;
      closeSheet({ restoreFocus: false });
      requestDayType(typeId);
      focusTypeBtn();
    } else if (action === 'use-default-type') {
      closeSheet({ restoreFocus: false });
      requestDayType(null);
      focusTypeBtn();
    }
  }
  sheetEl.addEventListener('click', onSheetClick);

  function onKeyDown(ev) {
    if (ev.key === 'Escape' && sheetOpen) {
      ev.preventDefault();
      closeSheet({ restoreFocus: true });
    }
  }

  document.addEventListener('keydown', onKeyDown);

  // ---------- saving ----------

  function scheduleFlush(delay = 400) {
    if (s.timer) clearTimeout(s.timer);
    s.timer = setTimeout(() => {
      s.timer = 0;
      flushPending();
    }, delay);
  }

  function flushPending() {
    if (!s.alive) return;
    if (s.timer) {
      clearTimeout(s.timer);
      s.timer = 0;
    }
    const keys = Object.keys(s.pending);
    const hasClosed = s.pendingClosed !== undefined;
    const hasDayType = s.pendingDayType !== undefined;
    if (!keys.length && !hasClosed && !hasDayType) return;
    if (s.inFlight) {
      scheduleFlush(250);
      return;
    }
    const reqDate = s.date;
    const values = s.pending;
    const closedChange = s.pendingClosed;
    const dayTypeChange = s.pendingDayType;
    s.pending = {};
    s.pendingClosed = undefined;
    s.pendingDayType = undefined;
    const payload = {};
    if (keys.length) payload.values = values;
    if (hasClosed) payload.closed = closedChange;
    if (hasDayType) payload.day_type = dayTypeChange;

    if (isOffline() || getQueued(reqDate)) {
      enqueue(reqDate, keys.length ? values : null, hasClosed ? closedChange : undefined, hasDayType ? dayTypeChange : undefined);
      setStatus('offline');
      if (!isOffline()) flushQueue();
      return;
    }

    s.inFlight = true;
    setStatus('saving');
    api.putDay(reqDate, payload).then((res) => {
      s.inFlight = false;
      s.seq += 1;
      if (res && res.date === reqDate) {
        saveDayCache(reqDate, res);
        announceSynced(reqDate, res);
      }
      if (!s.alive) return;
      if (s.date === reqDate && res) {
        const prevType = s.dayType;
        const prevSet = s.dayTypeSet;
        applyDayMeta(res);
        if (s.dayType !== prevType || s.dayTypeSet !== prevSet) rebuildDayTypeUi();
        refreshScores();
        const more = Object.keys(s.pending).length > 0 || s.pendingClosed !== undefined || s.pendingDayType !== undefined;
        if (more) {
          setStatus('saving');
          scheduleFlush(400);
        } else if (getQueued(reqDate)) {
          setStatus('offline');
          flushQueue();
        } else {
          setStatus('saved');
        }
      }
    }).catch(() => {
      s.inFlight = false;
      enqueue(reqDate, keys.length ? values : null, hasClosed ? closedChange : undefined, hasDayType ? dayTypeChange : undefined);
      if (!s.alive) return;
      setStatus('offline');
      const more = Object.keys(s.pending).length > 0 || s.pendingClosed !== undefined || s.pendingDayType !== undefined;
      if (s.date === reqDate && more) scheduleFlush(400);
    });
  }

  // ---------- editing ----------

  function applyChange(itemId, value) {
    const item = itemsById.get(itemId);
    if (!item) return;
    const next = value === undefined ? null : value;
    const prev = s.values[itemId] === undefined ? null : s.values[itemId];
    if (valuesEqual(prev, next)) return;
    if (next === null) delete s.values[itemId];
    else s.values[itemId] = next;
    s.values = { ...s.values };
    s.pending[itemId] = next;
    invalidateWeekDependentCaches();
    syncControl(item, s.values[itemId]);
    refreshAllDots();
    refreshAllDone();
    setStatus(isOffline() ? 'offline' : 'saving');
    scheduleFlush(400);
  }

  function requestClosed(value) {
    const next = Boolean(value);
    if (s.closed === next && s.pendingClosed === undefined) return;
    s.closed = next;
    s.pendingClosed = next;
    invalidateWeekDependentCaches();
    setStatus(isOffline() ? 'offline' : 'saving');
    refreshCloseCard();
    flushPending();
  }

  // Apply a day type locally straight away (hints, off rows, dots & sheets
  // follow immediately), then PUT {day_type} (or queue it offline).
  // target === null (or the date's default type) means "use default" (null on
  // the wire). Never touches values or closed.
  function requestDayType(target) {
    if (ctx.showDayType === false) return;
    const defaultId = s.dayTypeDefault;
    let chosen = null; // value to send: null = back to default
    if (target !== null && target !== undefined) {
      if (!ctx.dayTypes.some((t) => t.id === target)) return;
      chosen = target === defaultId ? null : target;
    }
    const nextType = chosen === null ? defaultId : chosen;
    const nextSet = chosen !== null;
    if (nextType === s.dayType && nextSet === s.dayTypeSet) return;
    s.dayType = nextType;
    s.dayTypeSet = nextSet;
    s.pendingDayType = chosen;
    invalidateWeekDependentCaches();
    setStatus(isOffline() ? 'offline' : 'saving');
    rebuildDayTypeUi();
    flushPending();
  }

  function toggleSection(btn) {
    const sec = btn.closest('.section');
    if (!sec) return;
    const id = sec.dataset.section;
    const nextCollapsed = sec.dataset.collapsed !== 'true';
    sec.dataset.collapsed = String(nextCollapsed);
    btn.setAttribute('aria-expanded', String(!nextCollapsed));
    s.collapsed[id] = nextCollapsed;
    writeCollapsed(s.collapsed);
  }

  function allDone(sectionId) {
    const group = groups.find((g) => g.id === sectionId);
    if (!group) return;
    for (const item of group.items) {
      if (item.type === 'bool') {
        if (s.values[item.id] !== true) applyChange(item.id, true);
      } else if (item.type === 'checklist') {
        // "All done" skips a checklist while its day-off toggle is on and
        // never sets or clears the toggle.
        if (isDayOffOn(item, s.values[item.id])) continue;
        const opts = item.options || [];
        if (!opts.length) continue;
        const cur = s.values[item.id] && typeof s.values[item.id] === 'object' ? { ...s.values[item.id] } : {};
        let changed = false;
        for (const o of opts) {
          if (cur[o.id] !== true) {
            cur[o.id] = true;
            changed = true;
          }
        }
        if (changed) applyChange(item.id, cur);
      }
    }
  }

  // ---------- events ----------

  function onClick(ev) {
    const actionEl = ev.target.closest('[data-action]');
    if (!actionEl || !screenEl.contains(actionEl)) return;
    const action = actionEl.dataset.action;

    if (action === 'prev-day') {
      location.hash = `#/today/${addDaysISO(s.date, -1)}`;
      return;
    }
    if (action === 'next-day') {
      if (s.date < todayISO()) location.hash = `#/today/${addDaysISO(s.date, 1)}`;
      return;
    }
    if (action === 'go-today') {
      location.hash = `#/today/${todayISO()}`;
      return;
    }
    if (action === 'toggle-section') {
      toggleSection(actionEl);
      return;
    }
    if (action === 'all-done') {
      const sec = actionEl.closest('.section');
      if (sec) allDone(sec.dataset.section);
      return;
    }
    if (action === 'toggle-off') {
      const row = actionEl.closest('.off-row');
      const body = row && row.querySelector('.off-body');
      if (!row || !body) return;
      const expanded = row.dataset.expanded !== 'true';
      row.dataset.expanded = String(expanded);
      actionEl.setAttribute('aria-expanded', String(expanded));
      body.hidden = !expanded;
      return;
    }
    if (action === 'open-close-sheet') {
      openCloseSheet(actionEl);
      return;
    }
    if (action === 'open-type-sheet') {
      openTypeSheet(actionEl);
      return;
    }
    if (action === 'reopen-day') {
      requestClosed(false);
      const closeBtn = closeCardEl && closeCardEl.querySelector('.close-btn');
      if (closeBtn) closeBtn.focus({ preventScroll: true });
      return;
    }

    const itemEl = actionEl.closest('.item');
    const item = itemEl ? itemsById.get(itemEl.dataset.item) : null;
    if (!item) return;

    switch (action) {
      case 'toggle-bool': {
        // unset → done → missed → unset
        const cur = s.values[item.id];
        const next = cur === true ? false : cur === false ? null : true;
        applyChange(item.id, next);
        break;
      }
      case 'toggle-chip': {
        if (isDayOffOn(item, s.values[item.id])) break;
        const cur = s.values[item.id] && typeof s.values[item.id] === 'object' ? { ...s.values[item.id] } : {};
        const opt = actionEl.dataset.option;
        cur[opt] = cur[opt] !== true;
        applyChange(item.id, cur);
        break;
      }
      case 'toggle-day-off': {
        if (!dayOffLabel(item)) break;
        const cur = s.values[item.id] && typeof s.values[item.id] === 'object' && !Array.isArray(s.values[item.id])
          ? { ...s.values[item.id] }
          : {};
        if (cur.day_off === true) {
          delete cur.day_off;
          const next = Object.keys(cur).length ? cur : null;
          applyChange(item.id, next);
        } else {
          cur.day_off = true;
          applyChange(item.id, cur);
        }
        break;
      }
      case 'now': {
        applyChange(item.id, nowHM());
        break;
      }
      case 'set-level': {
        // Only the tapped meal is written; other meals stay unset unless they
        // already have a value.
        const cur = s.values[item.id] && typeof s.values[item.id] === 'object' && !Array.isArray(s.values[item.id]) ? s.values[item.id] : {};
        const next = { ...cur };
        next[actionEl.dataset.meal] = actionEl.dataset.level;
        applyChange(item.id, next);
        break;
      }
      case 'set-choice': {
        applyChange(item.id, actionEl.dataset.option);
        break;
      }
      case 'set-scale': {
        const n = Number(actionEl.dataset.value);
        applyChange(item.id, s.values[item.id] === n ? null : n);
        break;
      }
      default:
        break;
    }
  }

  function onChange(ev) {
    const t = ev.target;
    if (!t || !t.matches || !t.matches('.time-input')) return;
    const itemEl = t.closest('.item');
    const item = itemEl ? itemsById.get(itemEl.dataset.item) : null;
    if (!item) return;
    const v = t.value ? t.value.slice(0, 5) : null;
    applyChange(item.id, v);
  }

  function onInput(ev) {
    const t = ev.target;
    if (!t || !t.matches || !t.matches('.text-input')) return;
    const itemEl = t.closest('.item');
    const item = itemEl ? itemsById.get(itemEl.dataset.item) : null;
    if (!item) return;
    const raw = t.value;
    applyChange(item.id, raw.trim() === '' ? null : raw);
  }

  function onFocusOut(ev) {
    const t = ev.target;
    if (t && t.matches && t.matches('.text-input') && !s.inFlight && (Object.keys(s.pending).length || s.pendingClosed !== undefined || s.pendingDayType !== undefined)) {
      flushPending();
    }
  }

  screenEl.addEventListener('click', onClick);
  screenEl.addEventListener('change', onChange);
  screenEl.addEventListener('input', onInput);
  screenEl.addEventListener('focusout', onFocusOut);

  // ---------- queue events (offline retries + flushes) ----------

  const unsubscribe = subscribeQueue((ev) => {
    if (!s.alive) return;
    if (ev.type === 'synced' && ev.date === s.date && ev.response) {
      const res = ev.response;
      s.seq += 1;
      invalidateWeekDependentCaches();
      saveDayCache(s.date, res);
      const prevType = s.dayType;
      const prevSet = s.dayTypeSet;
      s.scores = res.scores || s.scores;
      if (res.weekly && typeof res.weekly === 'object') s.weekly = res.weekly;
      s.overall = res.overall || s.overall;
      s.updatedAt = res.updated_at || s.updatedAt;
      if (s.pendingClosed === undefined && !s.inFlight) s.closed = Boolean(res.closed);
      if (s.pendingDayType === undefined && !s.inFlight) {
        s.dayType = typeof res.day_type === 'string' ? res.day_type : s.dayTypeDefault;
        s.dayTypeSet = Boolean(res.day_type_set);
      }
      if (s.dayType !== prevType || s.dayTypeSet !== prevSet) rebuildDayTypeUi();
      if (!s.inFlight) applyServerValues(res.values || {});
      refreshScores();
      if (!s.inFlight && !Object.keys(s.pending).length && s.pendingClosed === undefined && s.pendingDayType === undefined && !getQueued(s.date)) setStatus('saved');
    } else if (ev.type === 'queued' && ev.date === s.date) {
      setStatus('offline');
    } else if (ev.type === 'changed' && s.status === 'offline') {
      setStatus('offline');
    }
  });

  // ---------- initial state + first load ----------

  rebuildDayTypeUi();
  setStatus(queuedAtStart ? 'offline' : 'idle');

  const seqAtFetch = s.seq;
  api.getDay(date).then((day) => {
    if (!s.alive) return;
    if (s.seq !== seqAtFetch) return; // a save finished after this request started
    if (!day || day.date !== date) return;
    saveDayCache(date, day);
    s.scores = day.scores || {};
    if (day.weekly && typeof day.weekly === 'object') s.weekly = day.weekly;
    s.overall = day.overall || { status: 'none', score: null };
    if (day.updated_at) s.updatedAt = day.updated_at;
    const q = getQueued(date);
    if (q) {
      s.closed = typeof q.closed === 'boolean' ? q.closed : Boolean(day.closed);
    } else if (s.pendingClosed === undefined) {
      s.closed = Boolean(day.closed);
    }
    const prevType = s.dayType;
    const prevSet = s.dayTypeSet;
    if (q && Object.prototype.hasOwnProperty.call(q, 'day_type')) {
      const qdt = q.day_type;
      s.dayType = typeof qdt === 'string' ? qdt : s.dayTypeDefault;
      s.dayTypeSet = typeof qdt === 'string';
    } else if (s.pendingDayType !== undefined || s.inFlight) {
      // Keep the optimistic local type until our PUT settles.
      s.dayType = s.pendingDayType === undefined ? s.dayType : (s.pendingDayType === null ? s.dayTypeDefault : s.pendingDayType);
      s.dayTypeSet = s.pendingDayType === undefined ? s.dayTypeSet : s.pendingDayType !== null;
    } else {
      s.dayType = typeof day.day_type === 'string' ? day.day_type : s.dayTypeDefault;
      s.dayTypeSet = Boolean(day.day_type_set);
    }
    if (s.dayType !== prevType || s.dayTypeSet !== prevSet) rebuildDayTypeUi();
    refreshScores();
    if (q) {
      setStatus('offline');
      return;
    }
    const busy = s.inFlight || Object.keys(s.pending).length > 0 || s.pendingClosed !== undefined || s.pendingDayType !== undefined;
    if (!s.inFlight) applyServerValues(day.values || {});
    else refreshAllDots();
    if (!busy) setStatus(day.updated_at ? 'saved' : 'idle');
  }).catch(() => {
    if (!s.alive) return;
    setStatus('offline');
  });

  if (queuedAtStart) flushQueue();

  // ---------- cleanup ----------

  return function cleanup() {
    if (!s.alive) return;
    s.alive = false;
    if (s.timer) {
      clearTimeout(s.timer);
      s.timer = 0;
    }
    document.removeEventListener('keydown', onKeyDown);
    if (sheetOpen) closeSheet({ restoreFocus: false });
    sheetEl.remove();
    unsubscribe();
    const keys = Object.keys(s.pending);
    const hasClosed = s.pendingClosed !== undefined;
    const hasDayType = s.pendingDayType !== undefined;
    if (keys.length || hasClosed || hasDayType) {
      enqueue(s.date, keys.length ? s.pending : null, hasClosed ? s.pendingClosed : undefined, hasDayType ? s.pendingDayType : undefined);
      s.pending = {};
      s.pendingClosed = undefined;
      s.pendingDayType = undefined;
      if (!isOffline()) flushQueue();
    }
  };
}
