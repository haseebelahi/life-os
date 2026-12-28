// Item normalisation + status helpers shared by all screens.

import { weekdayCode } from './dates.js';

export const SECTIONS = [
  { id: 'morning', title: 'Morning' },
  { id: 'day', title: 'Day' },
  { id: 'evening', title: 'Evening' },
  { id: 'reflection', title: 'Reflection' },
];

export const DEFAULT_LEVELS = [
  { id: 'none', label: 'None' },
  { id: 'some', label: 'Some' },
  { id: 'heavy', label: 'Heavy' },
];

function titleCase(value) {
  return String(value || '')
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim();
}

function snake(value) {
  return String(value || '')
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');
}

export function normalizeOptions(list) {
  if (!Array.isArray(list)) return [];
  return list
    .map((o) => {
      if (typeof o === 'string') return { id: snake(o), label: titleCase(o) };
      if (!o || typeof o !== 'object') return null;
      const id = o.id ?? o.value ?? snake(o.label ?? '');
      const label = o.label ?? o.name ?? titleCase(id);
      return { id: String(id), label: String(label) };
    })
    .filter((o) => o && o.id);
}

export function normalizeItems(rawItems) {
  const seen = new Set();
  const list = Array.isArray(rawItems) ? rawItems : [];
  return list
    .filter((it) => it && typeof it === 'object' && it.id && !seen.has(it.id) && seen.add(it.id))
    .map((it, index) => {
      const type = String(it.type || 'bool').toLowerCase();
      const section = String(it.section || 'day').toLowerCase();
      const norm = {
        ...it,
        index,
        id: String(it.id),
        label: String(it.label ?? titleCase(it.id)),
        section,
        type,
        scored: it.scored !== false,
      };
      if (type === 'checklist' || type === 'choice') norm.options = normalizeOptions(it.options);
      if (type === 'meal_levels') {
        norm.meals = normalizeOptions(it.meals ?? it.options);
        const levels = normalizeOptions(it.levels);
        norm.levels = levels.length >= 2 ? levels : DEFAULT_LEVELS;
      }
      if (type === 'scale') {
        const min = Number.isFinite(Number(it.min)) ? Number(it.min) : 1;
        const max = Number.isFinite(Number(it.max)) ? Number(it.max) : 5;
        norm.min = min;
        norm.max = max;
        if (max < min) norm.max = min;
      }
      return norm;
    });
}

export function groupBySection(items) {
  const groups = SECTIONS.map((s) => ({
    ...s,
    items: items.filter((i) => i.section === s.id).sort((a, b) => a.index - b.index),
  }));
  const known = new Set(SECTIONS.map((s) => s.id));
  const extras = items.filter((i) => !known.has(i.section)).sort((a, b) => a.index - b.index);
  if (extras.length) groups.push({ id: 'other', title: 'Other', items: extras });
  return groups.filter((g) => g.items.length > 0);
}

export function isItemActive(item, iso) {
  if (item.active_from && iso < item.active_from) return false;
  if (item.active_to && iso > item.active_to) return false;
  return true;
}

const STATUSES = new Set(['green', 'yellow', 'red', 'none', 'inactive', 'pending', 'in_progress', 'off', 'rest']);

// ---------- weekends ----------

export const WEEKDAY_CODES = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];
export const DEFAULT_WEEKEND_DAYS = ['sat', 'sun'];

export function normalizeWeekendDays(list) {
  if (!Array.isArray(list)) return new Set(DEFAULT_WEEKEND_DAYS);
  const out = [];
  for (const entry of list) {
    const code = String(entry || '').trim().toLowerCase().slice(0, 3);
    if (WEEKDAY_CODES.includes(code) && !out.includes(code)) out.push(code);
  }
  return new Set(out);
}

// Weekend "off" items: not expected that day (never scored, never red).
export function isItemOff(item, iso, weekendDays) {
  if (!item || !weekendDays || item.weekend !== 'off') return false;
  return weekendDays.has(weekdayCode(iso));
}

// Weekend override object (e.g. { target, rule }) for an item on a weekend day.
export function weekendOverrideFor(item, iso, weekendDays) {
  if (!item || !weekendDays) return null;
  const w = item.weekend;
  if (!w || typeof w !== 'object' || Array.isArray(w)) return null;
  return weekendDays.has(weekdayCode(iso)) ? w : null;
}

// ---------- v2.1 day types ----------

export const DAY_TYPES = [
  { id: 'work', label: 'Working day' },
  { id: 'first_half_off', label: 'First half off' },
  { id: 'second_half_off', label: 'Second half off' },
  { id: 'off', label: 'Day off' },
];

export const DAY_TYPE_DESCRIPTIONS = {
  work: 'Standard working-day targets.',
  first_half_off: 'Morning off; work starts later in the day.',
  second_half_off: 'Morning work, afternoon off; work end not expected.',
  off: 'No work expected; relaxed day-off targets.',
};

export function normalizeDayTypes(list) {
  const source = Array.isArray(list) ? list : [];
  return DAY_TYPES.map((def) => {
    const hit = source.find((entry) => entry && typeof entry === 'object' && entry.id === def.id);
    const label = hit && typeof hit.label === 'string' && hit.label.trim() ? hit.label : def.label;
    return { id: def.id, label };
  });
}

export function dayTypeLabel(dayTypes, id) {
  const hit = (Array.isArray(dayTypes) ? dayTypes : []).find((t) => t.id === id);
  if (hit) return hit.label;
  const fallback = DAY_TYPES.find((t) => t.id === id);
  return fallback ? fallback.label : String(id || '');
}

export function dayTypeDescription(id) {
  return DAY_TYPE_DESCRIPTIONS[id] || 'Scoring follows this day type.';
}

// Resolve an item's override for an effective day type `typeId`.
// Lookup: item.day_types[typeId] if present; else if typeId === "off",
// item.weekend if present; else the plain item.
// The override is an object (shallow-merged over the item), "off" (not
// expected → status off), or "weekend" (reuse item.weekend; no-op if none).
// Returns { off, override, source } where source is "weekend" whenever the
// item's weekend override is in use (so hints can say "day-off target").
export function resolveTypeOverride(item, typeId) {
  if (!item || !typeId) return { off: false, override: null, source: null };
  const hasOwn = (obj, key) => Boolean(obj) && Object.prototype.hasOwnProperty.call(obj, key);
  const dt = item.day_types && typeof item.day_types === 'object' && !Array.isArray(item.day_types) ? item.day_types : null;
  let raw;
  let source = null;
  if (hasOwn(dt, typeId)) {
    raw = dt[typeId];
    source = 'day_types';
  } else if (typeId === 'off' && hasOwn(item, 'weekend') && item.weekend !== undefined) {
    raw = item.weekend;
    source = 'weekend';
  } else {
    return { off: false, override: null, source: null };
  }
  if (raw === 'weekend') {
    if (!hasOwn(item, 'weekend') || item.weekend === undefined) return { off: false, override: null, source: null };
    raw = item.weekend;
    source = 'weekend';
  }
  if (raw === 'off') return { off: true, override: null, source };
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) return { off: false, override: raw, source };
  return { off: false, override: null, source: null };
}

export function normalizeStatus(status) {
  return STATUSES.has(status) ? status : 'none';
}

export function itemStatus(day, itemId) {
  const entry = day && day.scores && day.scores[itemId];
  return entry ? normalizeStatus(entry.status) : 'none';
}

export function overallStatus(day) {
  const st = normalizeStatus(day && day.overall && day.overall.status);
  return st === 'inactive' ? 'none' : st;
}

export function overallScore(day) {
  const score = day && day.overall && day.overall.score;
  return typeof score === 'number' && Number.isFinite(score) ? score : null;
}

export function scoreStatusFromValue(score) {
  if (score >= 0.8) return 'green';
  if (score >= 0.55) return 'yellow';
  return 'red';
}

export function pctText(score) {
  return typeof score === 'number' && Number.isFinite(score) ? `${Math.round(score * 100)}%` : '–';
}

export function dayOffLabel(item) {
  if (!item || item.type !== 'checklist') return '';
  const cfg = item.day_off;
  if (!cfg || typeof cfg !== 'object' || Array.isArray(cfg)) return '';
  return typeof cfg.label === 'string' && cfg.label.trim() ? cfg.label : '';
}

export function isDayOffOn(item, value) {
  return Boolean(dayOffLabel(item))
    && Boolean(value)
    && typeof value === 'object'
    && !Array.isArray(value)
    && value.day_off === true;
}

export function isValuePresent(item, value) {
  if (value === null || value === undefined) return false;
  switch (item.type) {
    case 'bool':
      return typeof value === 'boolean';
    case 'checklist':
    case 'meal_levels':
      return typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length > 0;
    case 'text':
      return typeof value === 'string' && value.trim().length > 0;
    case 'scale':
      return typeof value === 'number' && Number.isFinite(value);
    case 'time':
    case 'choice':
      return typeof value === 'string' && value.length > 0;
    default:
      return Boolean(value);
  }
}

// What a status dot shows for an item:
// scored -> green / yellow / red / none ; unscored -> logged / none
export function dotState(item, day) {
  if (item.scored) {
    const st = itemStatus(day, item.id);
    return st === 'inactive' ? 'none' : st;
  }
  const values = day && day.values;
  return isValuePresent(item, values ? values[item.id] : undefined) ? 'logged' : 'none';
}

export function statusWord(status) {
  switch (status) {
    case 'green':
      return 'green';
    case 'yellow':
      return 'yellow';
    case 'red':
      return 'red';
    case 'pending':
      return 'pending';
    case 'in_progress':
      return 'in progress';
    case 'inactive':
      return 'not active';
    case 'off':
      return 'not expected';
    case 'rest':
      return 'Rest day';
    default:
      return 'not logged';
  }
}
