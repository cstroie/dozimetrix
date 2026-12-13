// The sign-in page (api/login.html): its text in the chosen language, the EN/RO switch, a
// notice on arrival (signed out, session expired), and a distinct message for each failure.

import { t, lang } from './core/i18n.js';
import { prefs } from './core/prefs.js';
import { safeNext } from './core/next.js';

const f = document.getElementById('f');
const go = document.getElementById('go');
const err = document.getElementById('err');
const notice = document.getElementById('notice');
const caps = document.getElementById('caps');
const params = new URLSearchParams(location.search);
let busy = false;
let noticeKey = params.has('bye') ? 'login.bye' : params.has('expired') ? 'login.expired' : null;
let errText = () => '';

// the notice is shown once: a reload or a bookmark of this address does not repeat it
if (noticeKey) {
  params.delete('bye');
  params.delete('expired');
  const q = params.toString();
  history.replaceState(null, '', `${location.pathname}${q ? `?${q}` : ''}`);
}

function paint() {
  document.documentElement.lang = lang();
  document.title = `${t('login.title')} · Dozimetrix`;
  for (const el of document.querySelectorAll('[data-i18n]')) {
    if (el === go && busy) continue;
    el.textContent = t(el.dataset.i18n);
  }
  for (const el of document.querySelectorAll('[data-i18n-label]')) el.setAttribute('aria-label', t(el.dataset.i18nLabel));
  for (const b of document.querySelectorAll('[data-lang]')) b.setAttribute('aria-pressed', String(b.dataset.lang === lang()));
  notice.hidden = !noticeKey;
  notice.textContent = noticeKey ? t(noticeKey) : '';
  err.textContent = errText();
  if (busy) setBusy(true);
}

function setBusy(on) {
  busy = on;
  go.disabled = on;
  if (on) {
    const spin = document.createElement('span');
    spin.className = 'spinner';
    spin.setAttribute('aria-hidden', 'true');
    go.replaceChildren(spin, document.createTextNode(t('login.busy')));
  } else {
    go.textContent = t('login.submit');
  }
}

/** The message for a failed answer (or none: a network error). */
function failure(r) {
  if (!r) return () => t('login.err.network');
  if (r.status === 401) return () => t('login.err.wrong');
  if (r.status === 429) {
    const s = parseInt(r.headers.get('Retry-After') || '', 10);
    const n = Math.max(1, Math.ceil((Number.isFinite(s) ? s : 900) / 60));
    return () => t('login.err.throttled').replace('{n}', n);
  }
  if (r.status === 503) return () => t('login.err.busy');
  if (r.status === 422) return () => t('login.err.long');
  return () => t('login.err.server').replace('{code}', r.status);
}

for (const b of document.querySelectorAll('[data-lang]')) {
  b.addEventListener('click', () => { prefs.set('lang', b.dataset.lang); paint(); });
}

const pw = f.elements.password;
for (const ev of ['keydown', 'keyup']) {
  pw.addEventListener(ev, (e) => { if (e.getModifierState) caps.hidden = !e.getModifierState('CapsLock'); });
}
pw.addEventListener('blur', () => { caps.hidden = true; });

f.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (busy) return;
  errText = () => '';
  noticeKey = null;
  paint();
  setBusy(true);
  let r = null;
  try {
    r = await fetch('/api/login', { method: 'POST', body: JSON.stringify(Object.fromEntries(new FormData(f))),
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' } });
  } catch { /* the server cannot be reached: r stays null */ }
  if (r && r.ok) {
    location.replace(safeNext(params.get('next')));
    return;
  }
  setBusy(false);
  errText = failure(r);
  paint();
  if (r && r.status === 401) pw.value = '';
  pw.focus();
});

paint();
