// Date helpers. All dates are local-time ISO strings (YYYY-MM-DD), never UTC.

export const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
export const MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];

export function pad2(n) {
  return String(n).padStart(2, '0');
}

export function toISO(date) {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

export function todayISO() {
  return toISO(new Date());
}

export function parseISO(iso) {
  const [y, m, d] = String(iso).split('-').map(Number);
  return new Date(y, (m || 1) - 1, d || 1);
}

export function isValidISO(iso) {
  if (typeof iso !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return false;
  const d = parseISO(iso);
  return !Number.isNaN(d.getTime()) && toISO(d) === iso;
}

export function addDaysISO(iso, n) {
  const d = parseISO(iso);
  d.setDate(d.getDate() + n);
  return toISO(d);
}

export function rangeISO(from, to) {
  const out = [];
  if (!from || !to || from > to) return out;
  let cur = from;
  let guard = 0;
  while (cur <= to && guard < 1000) {
    out.push(cur);
    cur = addDaysISO(cur, 1);
    guard += 1;
  }
  return out;
}

export function nowHM() {
  const d = new Date();
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

export function weekdayName(iso) {
  return WEEKDAYS[parseISO(iso).getDay()];
}

// Three-letter lowercase weekday code: sun, mon, tue, wed, thu, fri, sat.
export function weekdayCode(iso) {
  return WEEKDAYS[parseISO(iso).getDay()].slice(0, 3).toLowerCase();
}

export function formatDayTitle(iso) {
  const d = parseISO(iso);
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

export function formatLong(iso) {
  const d = parseISO(iso);
  return `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`;
}

export function formatShort(iso) {
  const d = parseISO(iso);
  return `${d.getDate()} ${MONTHS[d.getMonth()].slice(0, 3)}`;
}

// ---------- Months ----------

export function currentMonthKey() {
  return todayISO().slice(0, 7);
}

export function parseMonthKey(key) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(key || ''));
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  if (mo < 1 || mo > 12) return null;
  return { y, m: mo };
}

export function makeMonthKey(y, m) {
  return `${y}-${pad2(m)}`;
}

export function addMonths(y, m, delta) {
  const total = y * 12 + (m - 1) + delta;
  const ny = Math.floor(total / 12);
  const nm = (total % 12 + 12) % 12 + 1;
  return makeMonthKey(ny, nm);
}

export function daysInMonth(y, m) {
  return new Date(y, m, 0).getDate();
}

export function monthStartISO(y, m) {
  return `${y}-${pad2(m)}-01`;
}

export function monthEndISO(y, m) {
  return `${y}-${pad2(m)}-${pad2(daysInMonth(y, m))}`;
}

export function monthLabel(y, m) {
  return `${MONTHS[m - 1]} ${y}`;
}
