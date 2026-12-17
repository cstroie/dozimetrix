// Setting up the second factor (TOTP): the secret to add to an authenticator app, the first code
// that proves it, then the recovery codes, shown once. Used by the sign-in page (when the roles
// need it) and by the account menu. Nothing is stored on the server until the code matches.

import { h } from './dom.js';
import { t } from './i18n.js';

async function post(path, body) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `${r.status}`);
  return data;
}

/** Groups of four, as the apps show a key to type. */
const grouped = (s) => s.replace(/(.{4})/g, '$1 ').trim();

/**
 * Draw the setup into `host`; `onDone()` runs after the user has seen the recovery codes.
 * `cancel` (optional) adds a Cancel button.
 */
export async function totpSetupInto(host, { onDone, cancel } = {}) {
  const err = h('p', { class: 'error small', role: 'alert' });
  let setup;
  try { setup = await post('/api/me/totp/setup'); } catch (e) {
    host.replaceChildren(h('p', { class: 'error small', role: 'alert' }, e.message));
    return;
  }
  const code = h('input', { class: 'input mono', name: 'code', inputmode: 'numeric', autocomplete: 'one-time-code',
    maxlength: '6', pattern: '[0-9]{6}', required: true, 'aria-label': t('mfa.code') });
  const go = h('button', { class: 'btn primary', type: 'submit' }, t('mfa.confirm'));
  const form = h('form', { class: 'mfa-form' },
    h('p', { class: 'small' }, t('mfa.setup.intro')),
    h('ol', { class: 'small mfa-steps' },
      h('li', {}, t('mfa.setup.step1')),
      h('li', {}, t('mfa.setup.step2'),
        setup.qr ? h('img', { class: 'mfa-qr', src: setup.qr, alt: t('mfa.setup.qr'), width: '176', height: '176' }) : ' ',
        h('code', { class: 'mono mfa-secret', 'aria-label': t('mfa.secret') }, grouped(setup.secret)), ' ',
        h('a', { href: setup.uri, class: 'small' }, t('mfa.setup.open'))),
      h('li', {}, t('mfa.setup.step3'))),
    h('label', { class: 'field' }, h('span', {}, t('mfa.code')), code),
    err,
    h('div', { class: 'row jc-end' },
      cancel ? h('button', { class: 'btn', type: 'button', onclick: cancel }, t('shell.pw.cancel')) : null,
      go));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    go.disabled = true;
    err.textContent = '';
    try {
      const { recovery_codes: codes } = await post('/api/me/totp/confirm', { code: code.value });
      showCodes(host, codes, onDone);
    } catch (ex) {
      err.textContent = ex.message;
      go.disabled = false;
      code.select();
    }
  });
  host.replaceChildren(form);
  code.focus();
}

/** The recovery codes, shown once, with Copy; `onDone()` when the user says they are saved. */
export function showCodes(host, codes, onDone) {
  const done = h('button', { class: 'btn primary', type: 'button', onclick: () => onDone?.() }, t('mfa.codes.done'));
  const copy = h('button', { class: 'btn', type: 'button', onclick: async () => {
    try { await navigator.clipboard.writeText(codes.join('\n')); copy.textContent = t('mfa.codes.copied'); } catch { /* no clipboard: they can select the text */ }
  } }, t('mfa.codes.copy'));
  host.replaceChildren(h('div', { class: 'mfa-codes' },
    h('p', { class: 'small', role: 'status' }, t('mfa.codes.intro')),
    h('pre', { class: 'mono' }, codes.join('\n')),
    h('div', { class: 'row jc-end' }, copy, done)));
  done.focus();
}
