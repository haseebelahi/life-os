// Insights screen: logged-days summary, completion bars, inline SVG trend chart.

import { api } from './api.js';
import { esc, clamp } from './util.js';
import { todayISO, addDaysISO, rangeISO, parseISO, formatShort } from './dates.js';
import { isItemActive, normalizeStatus } from './status.js';

const PERIOD_KEY = 'lifeos.insightsPeriod.v1';

const SERIES_DEFS = [
  { id: 'stress', label: 'Stress', colorVar: '--series-stress' },
  { id: 'energy', label: 'Energy', colorVar: '--series-energy' },
  { id: 'mood', label: 'Mood', colorVar: '--series-mood' },
];

const cache = new Map(); // period -> days[]

function readPeriod() {
  try {
    const v = Number(localStorage.getItem(PERIOD_KEY));
    return v === 7 || v === 30 ? v : 30;
  } catch {
    return 30;
  }
}

function writePeriod(p) {
  try {
    localStorage.setItem(PERIOD_KEY, String(p));
  } catch { /* ignore */ }
}

function summarize(ctx, days, startISO, period) {
  const dates = rangeISO(startISO, addDaysISO(startISO, period - 1));
  const dayMap = new Map();
  for (const d of Array.isArray(days) ? days : []) {
    if (d && typeof d.date === 'string') dayMap.set(d.date, d);
  }

  let logged = 0;
  for (const d of dates) {
    if (dayMap.get(d) && dayMap.get(d).logged === true) logged += 1;
  }

  const items = [];
  for (const item of ctx.scoredItems) {
    const activeDates = dates.filter((d) => isItemActive(item, d));
    if (!activeDates.length) continue;
    // Completion % = average score over days where this item has a real
    // result (green / yellow / red). none, pending and inactive are excluded.
    let scoredDays = 0;
    let sum = 0;
    for (const d of activeDates) {
      const entry = dayMap.get(d);
      const st = normalizeStatus(entry && entry.scores && entry.scores[item.id] && entry.scores[item.id].status);
      if (st === 'green') {
        scoredDays += 1;
        sum += 1;
      } else if (st === 'yellow') {
        scoredDays += 1;
        sum += 0.5;
      } else if (st === 'red') {
        scoredDays += 1;
      }
    }
    if (!scoredDays) continue;
    items.push({ item, pct: (sum / scoredDays) * 100, scoredDays });
  }
  items.sort((a, b) => a.pct - b.pct || a.item.index - b.item.index);

  const series = SERIES_DEFS.filter((def) => ctx.itemsById.has(def.id)).map((def) => {
    const item = ctx.itemsById.get(def.id);
    const points = dates.map((d, i) => {
      const entry = dayMap.get(d);
      const raw = entry && entry.values ? entry.values[def.id] : null;
      const ok = typeof raw === 'number' && Number.isFinite(raw) && raw >= 1 && raw <= 5;
      return { i, date: d, value: ok ? raw : null };
    });
    return {
      id: def.id,
      label: def.label || item.label,
      colorVar: def.colorVar,
      points,
      hasData: points.some((p) => p.value !== null),
    };
  });

  return { dates, dayMap, logged, total: dates.length, items, series };
}

function buildChart(series, dates) {
  if (!dates.length) return '';
  const W = 360;
  const H = 190;
  const padL = 24;
  const padR = 8;
  const padT = 10;
  const padB = 24;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const n = dates.length;
  const xAt = (i) => padL + (n <= 1 ? plotW / 2 : (i / (n - 1)) * plotW);
  const yAt = (v) => padT + ((5 - v) / 4) * plotH;
  const parts = [];

  for (let v = 1; v <= 5; v += 1) {
    const y = yAt(v);
    parts.push(`<line class="chart-grid" x1="${padL}" x2="${W - padR}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}"/>`);
    parts.push(`<text class="chart-axis-text" x="${padL - 8}" y="${(y + 3.2).toFixed(1)}" text-anchor="end">${v}</text>`);
  }

  let labelIdx;
  if (n <= 7) {
    labelIdx = dates.map((_, i) => i);
  } else {
    labelIdx = [];
    for (let i = 0; i < n; i += 5) labelIdx.push(i);
    if (labelIdx[labelIdx.length - 1] !== n - 1) labelIdx.push(n - 1);
  }
  for (const i of labelIdx) {
    parts.push(`<text class="chart-axis-text" x="${xAt(i).toFixed(1)}" y="${H - 7}" text-anchor="middle">${parseISO(dates[i]).getDate()}</text>`);
  }

  const dotR = n <= 7 ? 3.8 : 2.5;
  const count = series.length;
  series.forEach((sr, si) => {
    if (!sr.hasData) return;
    const dx = (si - (count - 1) / 2) * 1.8;
    const xFor = (i) => xAt(i) + dx;
    let seg = '';
    let prevIdx = null;
    const flushSeg = () => {
      if (seg) {
        parts.push(`<path class="chart-line" style="stroke: var(${sr.colorVar})" d="${seg}"/>`);
        seg = '';
      }
    };
    for (const p of sr.points) {
      if (p.value === null) {
        flushSeg();
        prevIdx = null;
        continue;
      }
      const px = xFor(p.i).toFixed(1);
      const py = yAt(p.value).toFixed(1);
      if (prevIdx !== null && prevIdx === p.i - 1 && seg) seg += ` L ${px} ${py}`;
      else {
        flushSeg();
        seg = `M ${px} ${py}`;
      }
      prevIdx = p.i;
    }
    flushSeg();
    for (const p of sr.points) {
      if (p.value === null) continue;
      parts.push(`<circle class="chart-dot" cx="${xFor(p.i).toFixed(1)}" cy="${yAt(p.value).toFixed(1)}" r="${dotR}" style="fill: var(${sr.colorVar})"><title>${esc(sr.label)}: ${p.value} · ${esc(formatShort(p.date))}</title></circle>`);
    }
  });

  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Line chart of stress, energy and mood over the last ${n} days" preserveAspectRatio="xMidYMid meet">${parts.join('')}</svg>`;
}

function summaryHtml(summary, period, startISO) {
  const { logged, total, items, series, dates } = summary;
  const loggedPct = total ? Math.round((logged / total) * 100) : 0;
  const endISO = addDaysISO(startISO, Math.max(0, total - 1));

  const streakCard = `<section class="card streak-card">
    <p class="streak-line">Logged <strong>${logged}</strong> of <strong>${total}</strong> days</p>
    <div class="streak-track" aria-hidden="true"><span style="width:${clamp(loggedPct, 0, 100)}%"></span></div>
    <p class="streak-sub">${period === 7 ? 'Past week' : 'Past 30 days'} · ${esc(formatShort(startISO))} – ${esc(formatShort(endISO))}</p>
  </section>`;

  const barsHtml = items.length
    ? `<ul class="bars">${items.map(({ item, pct, scoredDays }) => {
        const rounded = Math.round(clamp(pct, 0, 100));
        const tone = rounded >= 80 ? 'green' : rounded >= 55 ? 'yellow' : 'red';
        const days = `<span class="bar-days">${scoredDays} ${scoredDays === 1 ? 'day' : 'days'}</span>`;
        return `<li class="bar-row">
          <div class="bar-head"><span class="bar-label">${esc(item.label)}${days}</span><span class="bar-pct">${rounded}%</span></div>
          <div class="bar-track" role="img" aria-label="${esc(item.label)}: ${rounded} percent on ${scoredDays} ${scoredDays === 1 ? 'day' : 'days'}"><span class="bar-fill" data-tone="${tone}" style="width:${clamp(pct, 0, 100).toFixed(1)}%"></span></div>
        </li>`;
      }).join('')}</ul>`
    : '<p class="empty-note">No scored days for any item in this period yet.</p>';

  const completionCard = `<section class="card card-pad">
    <div class="card-head card-head-split">
      <h2 class="card-title">Completion by item</h2>
      <span class="card-note">worst first</span>
    </div>
    <p class="card-sub card-sub-top">Scored days only · green = full · yellow = half · red = zero</p>
    ${barsHtml}
  </section>`;

  const anyData = series.some((sr) => sr.hasData);
  const legend = `<div class="chart-legend">${series.map((sr) => `<span class="legend-item" data-empty="${!sr.hasData}" style="--series: var(${sr.colorVar})"><i aria-hidden="true"></i>${esc(sr.label)}</span>`).join('')}</div>`;
  const chartHtml = anyData
    ? buildChart(series, dates)
    : '<p class="chart-empty">Nothing logged yet. Track stress, energy or mood on the Today screen to see trends here.</p>';

  // The trend card only appears when the configured items include at least
  // one of the known scale series (it degrades away for other configs).
  const chartCard = series.length
    ? `<section class="card card-pad">
    <div class="card-head">
      <h2 class="card-title">Stress, energy &amp; mood</h2>
      <p class="card-sub">Scale 1 to 5 · tracked, not scored</p>
    </div>
    ${legend}
    ${chartHtml}
  </section>`
    : '';

  return streakCard + chartCard + completionCard;
}

export function renderInsights(root, { ctx }) {
  let alive = true;
  let period = readPeriod();
  let days = cache.has(period) ? cache.get(period) : null;
  let error = false;

  root.innerHTML = '<section class="screen insights-screen"></section>';
  const screenEl = root.firstElementChild;

  function render() {
    if (!alive) return;
    const today = todayISO();
    const startISO = addDaysISO(today, -(period - 1));
    let content;
    if (days === null) {
      content = '<div class="card card-pad"><p class="empty-note">Loading…</p></div>';
    } else {
      const summary = summarize(ctx, days, startISO, period);
      content = `${error ? '<div class="notice">Offline — couldn\'t refresh insights data.</div>' : ''}${summaryHtml(summary, period, startISO)}`;
    }
    screenEl.innerHTML = `<header class="page-head">
      <div class="page-head-text">
        <p class="eyebrow">Insights</p>
        <h1 class="page-title">Last ${period} days</h1>
      </div>
      <div class="seg seg-period" role="group" aria-label="Period">
        <button type="button" data-action="set-period" data-period="7" aria-pressed="${period === 7}">7 days</button>
        <button type="button" data-action="set-period" data-period="30" aria-pressed="${period === 30}">30 days</button>
      </div>
    </header>
    <div class="content-stack">${content}</div>`;
  }

  function fetchPeriod(p) {
    const today = todayISO();
    const startISO = addDaysISO(today, -(p - 1));
    api.getRange(startISO, today).then((res) => {
      if (!alive) return;
      const fetched = Array.isArray(res && res.days) ? res.days : [];
      cache.set(p, fetched);
      if (period === p) {
        days = fetched;
        error = false;
        render();
      }
    }).catch(() => {
      if (!alive) return;
      if (period === p) {
        if (!cache.has(p)) days = [];
        error = true;
        render();
      }
    });
  }

  function setPeriod(p) {
    if (p !== 7 && p !== 30) return;
    if (p === period) return;
    period = p;
    writePeriod(p);
    error = false;
    days = cache.has(p) ? cache.get(p) : null;
    render();
    fetchPeriod(p);
  }

  screenEl.addEventListener('click', (ev) => {
    const target = ev.target.closest('[data-action="set-period"]');
    if (!target || !screenEl.contains(target)) return;
    setPeriod(Number(target.dataset.period));
  });

  render();
  fetchPeriod(period);

  return function cleanup() {
    alive = false;
  };
}
