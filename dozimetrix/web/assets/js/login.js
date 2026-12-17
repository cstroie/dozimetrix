// The sign-in page (api/login.html): its text in the chosen language, the EN/RO switch, a
// notice on arrival (signed out, session expired), and a distinct message for each failure.

import { t, lang } from './core/i18n.js';
import { prefs } from './core/prefs.js';
import { safeNext } from './core/next.js';
import { totpSetupInto } from './core/mfa.js';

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
    const body = await r.json().catch(() => ({}));
    if (body.mfa === 'code') { trustDays = body.trust_days || 0; setBusy(false); show('code'); return; }
    if (body.mfa === 'enrol') { setBusy(false); show('enrol'); return; }
    location.replace(safeNext(params.get('next')));
    return;
  }
  setBusy(false);
  errText = failure(r);
  paint();
  if (r && r.status === 401) pw.value = '';
  pw.focus();
});

// ---- the second factor: the code step, or setting it up when the roles need it -------------
const f2 = document.getElementById('f2');
const err2 = document.getElementById('err2');
const go2 = document.getElementById('go2');
const enrol = document.getElementById('enrol');
const done = () => location.replace(safeNext(params.get('next')));
let trustDays = 0;  // the server's [security] trusted_device_days; 0 hides the box

function show(which) {
  f.hidden = which !== 'password';
  f2.hidden = which !== 'code';
  enrol.hidden = which !== 'enrol';
  if (which === 'code') {
    document.getElementById('trust-row').hidden = !trustDays;
    document.getElementById('trust-label').textContent = t('mfa.trust').replace('{n}', Math.round(trustDays));
    f2.elements.code.focus();
  }
  if (which === 'enrol') totpSetupInto(document.getElementById('enrol-body'), { onDone: done });
}

f2.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  go2.disabled = true;
  err2.textContent = '';
  let r = null;
  try {
    r = await fetch('/api/login/totp', { method: 'POST', body: JSON.stringify({ code: f2.elements.code.value, trust: f2.elements.trust.checked }),
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' } });
  } catch { /* unreachable: r stays null */ }
  go2.disabled = false;
  if (r && r.ok) {
    const body = await r.json().catch(() => ({}));
    if (body.recovery_left !== undefined && body.recovery_left <= 2) {
      alert(t('mfa.login.fewLeft').replace('{n}', body.recovery_left));
    }
    done();
    return;
  }
  if (r && r.status === 401) {
    const body = await r.json().catch(() => ({}));
    if (body.error === 'sign in again') { show('password'); errText = () => t('mfa.login.expired'); paint(); return; }
    err2.textContent = t('mfa.login.wrong');
  } else {
    err2.textContent = failure(r)();
  }
  f2.elements.code.select();
});

paint();

// signed in already, but the roles need a second factor not set up yet: straight to the setup
fetch('/api/me', { headers: { Accept: 'application/json' } })
  .then((r) => (r.ok ? r.json() : null))
  .then((me) => { if (me?.mfa?.enrol_now) show('enrol'); })
  .catch(() => {});
