// A study's alerts on the study page. alertsPanel: each alert with its value against the limit,
// the message and the rule's rationale (why it alerts, what to check). recurrencePanels: for a
// per-patient alert (studies per patient, same exam, cumulative dose), the patient's studies in the
// rule's window as a table, the study that raised it marked.

import { h, icon, panelHead, loading, toast } from '../core/dom.js';
import { num, dap, dapUnit } from '../core/format.js';
import { alertStudies, ackAlert, studyHref, openIncident, me } from '../core/api.js';
import { categoryOf } from '../core/flags.js';

const bar = (a) => h('span', { class: `flagbar ${a.level} cat-${categoryOf(a.kind)}`, 'aria-hidden': 'true' });

function ackPart(a) {
  if (a.status !== 'open') {
    return h('span', { class: 'muted small' }, `acknowledged by ${a.ack_by || '—'}${a.ack_at ? ` · ${a.ack_at.replace('T', ' ')}` : ''}${a.ack_note ? ` · “${a.ack_note}”` : ''}`);
  }
  const btn = h('button', { class: 'btn xs', type: 'button' }, 'Acknowledge');
  btn.addEventListener('click', async () => {
    try { await ackAlert(a.id, null); btn.replaceWith(h('span', { class: 'muted small' }, 'acknowledged')); } catch (err) { toast(err.message); }
  });
  return btn;
}

// An incident record for the alert (admin): opens the one already open for it, else a new one.
function investigateButton(a) {
  const btn = h('button', { class: 'btn xs ghost', type: 'button', title: 'Open an incident record for this alert: cause, actions, outcome, reportable?', hidden: true }, 'Investigate');
  me().then((u) => { btn.hidden = !u?.roles.includes('admin'); }).catch(() => {});
  btn.addEventListener('click', async () => {
    try {
      const r = await openIncident({ alert_id: a.id });
      location.href = `incidents.html?id=${r.id}`;
    } catch (e) {
      const open = /incident (\d+) is already open/.exec(e.message);
      if (open) location.href = `incidents.html?id=${open[1]}`;
      else toast(e.message);
    }
  });
  return btn;
}

// A collapsed "Why this rule" would print as a bare "▶ Why this rule": open them for the page.
let printOpening = false;
function openForPrint() {
  if (printOpening) return;
  printOpening = true;
  const closed = [...document.querySelectorAll('.alert-detail details:not([open])')];
  for (const d of closed) d.open = true;
  window.addEventListener('afterprint', () => { for (const d of closed) d.open = false; printOpening = false; }, { once: true });
}

/** The Alerts panel: one block per alert, more than the one-line message. */
export function alertsPanel(alerts) {
  if (!alerts?.length) return null;
  window.addEventListener('beforeprint', openForPrint);
  return h('section', { class: 'panel', id: 'alerts', 'aria-labelledby': 'h-al' }, panelHead('Alerts', { id: 'h-al' }),
    alerts.map((a) => h('div', { class: 'readout alert-detail' },
      h('span', { class: 'l' }, bar(a), ' ', h('span', { class: `tag ${a.level}` }, a.level === 'alert' ? 'alert' : 'warning'), ' ', a.name),
      h('span', { class: 'sub' },
        a.value ? h('span', { class: 'mono' }, a.value, a.limit && a.limit !== '—' ? h('span', { class: 'muted' }, ` · limit ${a.limit}`) : '') : null,
        h('div', {}, a.text),
        a.also?.length ? h('div', { class: 'muted small' }, `Also past: ${a.also.join(' · ')}`) : null,
        a.per_patient ? h('div', { class: 'muted small' }, 'The patient’s studies behind it are listed below the exposures.') : null,
        a.note ? h('details', { class: 'small' }, h('summary', { class: 'muted' }, 'Why this rule'), h('p', { class: 'muted', style: { margin: '4px 0 0' } }, a.note)) : null,
        h('div', { class: 'row', style: { 'margin-top': '4px', gap: 'var(--sp-2)', 'justify-content': 'flex-end' } }, investigateButton(a), ackPart(a))))));
}

function dose(x) {
  return [x.dlp != null ? `DLP ${num(x.dlp, 0)} mGy·cm` : null,
    x.effective_dose != null ? `E ≈ ${num(x.effective_dose, 1)} mSv` : null,
    x.dap != null ? `DAP ${dap(x.dap)} ${dapUnit()}` : null,
    x.kar != null ? `Ka,r ${num(x.kar * 1000, 0)} mGy` : null].filter(Boolean).join(' · ') || '—';
}

function studiesTable(list) {
  const head = ['Date', 'Modality', 'Exam', 'Study', 'Device', 'Dose'];
  return h('div', { class: 'panel-scroll' }, h('table', { class: 'grid' },
    h('thead', {}, h('tr', {}, head.map((c) => h('th', {}, c)))),
    h('tbody', {}, list.map((x) => h('tr', { class: x.current ? 'hot' : '' },
      h('td', { class: 'mono small' }, x.time.replace('T', ' ')),
      h('td', { class: 'mono' }, x.modality || ''),
      h('td', { class: 'mono small' }, (x.exams || []).join(', ') || '—'),
      h('td', {}, x.current ? h('span', {}, x.description || x.modality, ' ', h('span', { class: 'tag warn' }, 'this study'))
        : h('a', { href: studyHref({ id: x.id }) }, x.description || x.accession || x.modality)),
      h('td', { class: 'small' }, x.device || '—'),
      h('td', { class: 'r mono small' }, dose(x)))))));
}

/** One large panel per per-patient alert, with the patient's studies in the rule's window. */
export function recurrencePanels(alerts) {
  return (alerts || []).filter((a) => a.per_patient).map((a) => {
    const body = h('div', {}, loading());
    alertStudies(a.id).then((list) => {
      body.replaceChildren(studiesTable(list), h('p', { class: 'muted small', style: { padding: '0 12px' } },
        `${list.length} ${a.kind === 'repeat_exam' ? 'studies with the same exam code' : 'studies'} in the ${a.window_days} days up to this one, this one included`
        + (a.kind === 'cumulative' ? `: ${a.value}` : '') + '.'));
    }).catch((err) => body.replaceChildren(h('p', { class: 'error' }, err.message)));
    return h('section', { class: 'panel recurrence' },
      panelHead(h('span', {}, bar(a), ' ', `${a.name}`), {}, h('span', { class: 'muted small mono' }, `${a.value} · limit ${a.limit}`)), body);
  });
}

/** The title bar's badge: how many alerts are open, coloured by the highest level; jumps to the panel. */
export function alertChip(alerts) {
  const open = (alerts || []).filter((a) => a.status === 'open');
  if (!open.length) return null;
  const level = open.some((a) => a.level === 'alert') ? 'alert' : 'warn';
  const n = open.length;
  const words = `open ${level === 'alert' ? 'alert' : 'warning'}${n > 1 ? 's' : ''}`;
  return h('a', { class: `btn alert-chip ${level}`, href: '#alerts', title: open.map((a) => a.name).join('\n'), 'aria-label': `${n} ${words}` },
    icon('alerts', 15, 2), h('span', {}, String(n)), h('span', { class: 'chip-words' }, words));
}
