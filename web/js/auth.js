// Auth flow screens: "Who's checking in?" picker + PIN pad (enter / create / confirm).

import { api } from './api.js';
import { esc } from './util.js';
import { ICON } from './icons.js';

const LOGO = `<svg class="auth-logo" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
  <defs>
    <radialGradient id="authLogoBg" cx="50%" cy="26%" r="88%">
      <stop offset="0%" stop-color="#27272f"/>
      <stop offset="100%" stop-color="#0b0b0e"/>
    </radialGradient>
    <linearGradient id="authLogoRing" x1="14" y1="14" x2="52" y2="52" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#22c55e"/>
      <stop offset="52%" stop-color="#eab308"/>
      <stop offset="100%" stop-color="#ef4444"/>
    </linearGradient>
  </defs>
  <rect width="64" height="64" rx="15" fill="url(#authLogoBg)"/>
  <rect x="0.5" y="0.5" width="63" height="63" rx="14.5" fill="none" stroke="rgba(255,255,255,0.08)"/>
  <circle cx="32" cy="32" r="16.5" fill="none" stroke="url(#authLogoRing)" stroke-width="5.5" stroke-linecap="round"/>
  <circle cx="32" cy="32" r="5.2" fill="#f2f2f4"/>
</svg>`;

function initialOf(name) {
  const s = String(name || '').trim();
  return s ? s[0].toUpperCase() : '?';
}

export function mountPicker(root, { users, onPick }) {
  const list = (Array.isArray(users) ? users : []).filter((u) => u && typeof u.id === 'string');
  const buttons = list
    .map((u) => `<button type="button" class="user-btn" data-action="pick-user" data-id="${esc(u.id)}">
        <span class="user-avatar" aria-hidden="true">${esc(initialOf(u.name || u.id))}</span>
        <span class="user-name">${esc(u.name || u.id)}</span>
        <span class="user-arrow" aria-hidden="true">${ICON.chevronRight}</span>
      </button>`)
    .join('');
  root.innerHTML = `<section class="screen auth-screen picker-screen">
    <div class="auth-hero">
      ${LOGO}
      <p class="eyebrow">Life OS</p>
      <h1 class="auth-title">Who's checking in?</h1>
      <p class="auth-sub">Pick your name to continue.</p>
    </div>
    <div class="user-list" role="group" aria-label="Family members">
      ${buttons || '<p class="empty-note">No one is set up on this server yet.</p>'}
    </div>
    <p class="auth-foot">Private to this household · protected by PIN</p>
  </section>`;

  const screenEl = root.firstElementChild;
  const onClick = (ev) => {
    const btn = ev.target.closest('[data-action="pick-user"]');
    if (!btn || !screenEl.contains(btn)) return;
    const user = list.find((u) => u.id === btn.dataset.id);
    if (user) onPick(user);
  };
  screenEl.addEventListener('click', onClick);
  return () => screenEl.removeEventListener('click', onClick);
}

export function mountPin(root, { user, onBack, onSignedIn, onPinSet }) {
  const name = user.name || user.id;
  let step = user.has_pin === false ? 'create' : 'enter';
  let pendingPin = '';
  let digits = '';
  let busy = false;
  let lockUntil = 0;
  let lockTimer = null;
  let submitTimer = null;
  let alive = true;

  const titleFor = () => (step === 'create' ? 'Create a 4-digit PIN' : step === 'confirm' ? 'Confirm your PIN' : 'Enter your PIN');
  const subFor = () => {
    if (step === 'create') return `First time here, ${name}? Choose a 4-digit PIN you'll remember.`;
    if (step === 'confirm') return 'Type the same 4 digits once more.';
    return `Welcome back, ${name}.`;
  };

  const keyHtml = (n) => `<button type="button" class="pin-key" data-action="pin-digit" data-digit="${n}" aria-label="${n}">${n}</button>`;

  root.innerHTML = `<section class="screen auth-screen pin-screen">
    <header class="pin-top">
      <button type="button" class="icon-btn pin-back" data-action="pin-back" aria-label="Back">${ICON.chevronLeft}</button>
      <span class="pin-brand">Life OS</span>
      <span class="pin-spacer" aria-hidden="true"></span>
    </header>
    <div class="pin-head">
      <div class="pin-avatar" aria-hidden="true">${esc(initialOf(name))}</div>
      <h1 class="pin-title" data-role="pin-title"></h1>
      <p class="pin-sub" data-role="pin-sub"></p>
    </div>
    <div class="pin-dots" data-role="pin-dots" role="status" aria-live="polite"></div>
    <p class="pin-error" data-role="pin-error" role="alert" aria-live="assertive"></p>
    <div class="pin-pad" data-role="pin-pad" role="group" aria-label="PIN keypad">
      ${[1, 2, 3, 4, 5, 6, 7, 8, 9].map(keyHtml).join('')}
      <span class="pin-key-spacer" aria-hidden="true"></span>
      ${keyHtml(0)}
      <button type="button" class="pin-key pin-key-util" data-action="pin-backspace" aria-label="Delete last digit">${ICON.backspace}</button>
    </div>
    <button type="button" class="pin-cancel" data-action="pin-back">Choose someone else</button>
  </section>`;

  const screenEl = root.firstElementChild;
  const titleEl = screenEl.querySelector('[data-role="pin-title"]');
  const subEl = screenEl.querySelector('[data-role="pin-sub"]');
  const dotsEl = screenEl.querySelector('[data-role="pin-dots"]');
  const errorEl = screenEl.querySelector('[data-role="pin-error"]');
  const padEl = screenEl.querySelector('[data-role="pin-pad"]');
  const keys = [...screenEl.querySelectorAll('.pin-key')];

  const isLocked = () => lockUntil > Date.now();
  const lockedMinutes = () => Math.max(1, Math.ceil((lockUntil - Date.now()) / 60000));

  function refreshDots() {
    dotsEl.innerHTML = [0, 1, 2, 3].map((i) => `<span class="pin-dot" data-filled="${i < digits.length}"></span>`).join('');
    dotsEl.setAttribute('aria-label', `${digits.length} of 4 digits entered`);
  }

  function setError(text, kind = 'error') {
    errorEl.textContent = text || '';
    if (text) errorEl.dataset.kind = kind;
    else delete errorEl.dataset.kind;
  }

  function refreshChrome() {
    titleEl.textContent = titleFor();
    subEl.textContent = subFor();
    refreshDots();
    const locked = isLocked();
    padEl.classList.toggle('is-busy', busy);
    padEl.classList.toggle('is-locked', locked);
    for (const k of keys) k.disabled = busy || locked;
  }

  function shake() {
    dotsEl.classList.remove('shake');
    void dotsEl.offsetWidth;
    dotsEl.classList.add('shake');
  }

  function updateLockMessage() {
    const mins = lockedMinutes();
    setError(`Too many wrong attempts. Try again in ${mins} ${mins === 1 ? 'minute' : 'minutes'}.`, 'locked');
  }

  function startLock(seconds) {
    const secs = Math.max(1, Number(seconds) || 0);
    lockUntil = Date.now() + secs * 1000;
    digits = '';
    pendingPin = '';
    busy = false;
    updateLockMessage();
    refreshChrome();
    if (lockTimer) clearInterval(lockTimer);
    lockTimer = setInterval(() => {
      if (!alive) return;
      if (Date.now() < lockUntil) {
        updateLockMessage();
      } else {
        clearInterval(lockTimer);
        lockTimer = null;
        lockUntil = 0;
        setError('You can try again now.', 'info');
        refreshChrome();
      }
    }, 1000);
  }

  function submitPin(pin) {
    busy = true;
    refreshChrome();
    api.createSession(user.id, pin).then((res) => {
      if (!alive) return;
      busy = false;
      if (!res || typeof res.token !== 'string' || !res.user || typeof res.user.id !== 'string') {
        throw new Error('Unexpected session response');
      }
      if (typeof onPinSet === 'function') onPinSet(user.id);
      onSignedIn({ token: res.token, user: { id: res.user.id, name: String(res.user.name || res.user.id) } });
    }).catch((err) => {
      if (!alive) return;
      busy = false;
      digits = '';
      pendingPin = '';
      if (step === 'confirm') step = 'create';
      const status = err && err.status;
      const data = err && err.data;
      if (status === 423) {
        const secs = Number(data && (data.retry_after_seconds ?? (data.detail && data.detail.retry_after_seconds))) || 900;
        startLock(secs);
        return;
      }
      refreshChrome();
      shake();
      if (status === 401) setError('Wrong PIN. Try again.', 'error');
      else if (status === 404) setError('That person is no longer set up on this server.', 'error');
      else if (status === 400) setError('PIN must be exactly 4 digits.', 'error');
      else setError("Couldn't reach the server. Check your connection and try again.", 'error');
    });
  }

  function handleComplete() {
    if (busy || isLocked() || digits.length !== 4) return;
    if (step === 'create') {
      pendingPin = digits;
      digits = '';
      step = 'confirm';
      setError('');
      refreshChrome();
      return;
    }
    if (step === 'confirm') {
      if (digits !== pendingPin) {
        pendingPin = '';
        digits = '';
        step = 'create';
        setError("PINs didn't match. Try again.", 'error');
        refreshChrome();
        shake();
        return;
      }
      submitPin(pendingPin);
      return;
    }
    submitPin(digits);
  }

  function onDigit(d) {
    if (!alive || busy || isLocked() || digits.length >= 4) return;
    setError('');
    digits += String(d);
    refreshDots();
    if (digits.length === 4) {
      if (submitTimer) clearTimeout(submitTimer);
      submitTimer = setTimeout(() => {
        submitTimer = null;
        if (alive) handleComplete();
      }, 140);
    }
  }

  function onBackspace() {
    if (!alive || busy || isLocked()) return;
    if (!digits.length) return;
    if (submitTimer) {
      clearTimeout(submitTimer);
      submitTimer = null;
    }
    digits = digits.slice(0, -1);
    setError('');
    refreshDots();
  }

  function goBack() {
    if (busy) return;
    if (submitTimer) {
      clearTimeout(submitTimer);
      submitTimer = null;
    }
    if (step === 'confirm') {
      step = 'create';
      pendingPin = '';
      digits = '';
      setError('');
      refreshChrome();
      return;
    }
    onBack();
  }

  function onClick(ev) {
    const actionEl = ev.target.closest('[data-action]');
    if (!actionEl || !screenEl.contains(actionEl)) return;
    const action = actionEl.dataset.action;
    if (action === 'pin-digit') onDigit(actionEl.dataset.digit);
    else if (action === 'pin-backspace') onBackspace();
    else if (action === 'pin-back') goBack();
  }

  function onKeyDown(ev) {
    if (!alive) return;
    const t = ev.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return;
    if (ev.key === 'Backspace') {
      ev.preventDefault();
      onBackspace();
      return;
    }
    if (ev.key === 'Escape') {
      ev.preventDefault();
      goBack();
      return;
    }
    if (/^[0-9]$/.test(ev.key)) {
      ev.preventDefault();
      onDigit(ev.key);
    }
  }

  screenEl.addEventListener('click', onClick);
  document.addEventListener('keydown', onKeyDown);
  refreshChrome();

  return function cleanup() {
    alive = false;
    if (lockTimer) {
      clearInterval(lockTimer);
      lockTimer = null;
    }
    if (submitTimer) {
      clearTimeout(submitTimer);
      submitTimer = null;
    }
    screenEl.removeEventListener('click', onClick);
    document.removeEventListener('keydown', onKeyDown);
  };
}
