// Alerts: every alert raised by the rules (Admin › Alerts), filtered by status, rule,
// level, modality and study date. Select rows and acknowledge them with a note; the note
// and who acknowledged are kept on the alert and in the audit log.

import '../components/dx-shell.js';
import { h, clear, loading, append, toast } from '../core/dom.js';
import { num, smart, dap, dapUnit, mgy } from '../core/format.js';
import { rememberAlerts, markCurrent } from '../core/study-nav.js';
import { alertList, alertStudies, alertSummary, ackAlerts, studyHref, modalities, openIncident } from '../core/api.js';
import { prefs } from '../core/prefs.js';
import { adminDefaults, defaultsActions } from '../core/page-defaults.js';
import { live } from '../core/live.js';

const page = document.getElementById('page');
const PAGE = 100;
const defaults = await adminDefaults('alerts');
// the page's filters before the user's own: built-in, then the admin's default for everyone
const BASE = { status: 'open', rule: '', level: '', modality: '', since: '', until: '', ...defaults.value };
const f = { ...BASE, ...(prefs.get('alerts.filters') || {}) };
// the modality filter is a group, as on the other pages (DX/CR together); an older CR choice is DX/CR
const groups = await modalities().catch(() => []);
for (const o of [f, BASE]) if (o.modality && !groups.some((p) => p.code === o.modality)) o.modality = groups.find((p) => p.modalities.includes(o.modality))?.code ?? o.modality;
let offset = 0;
const selected = new Set();
// new or acknowledged alerts elsewhere (checked once a minute): offer a refresh, never jump
const fresh = h('button', { class: 'btn primary', type: 'button', style: { display: 'none' }, title: 'Alerts changed since this list was loaded',
  onclick: () => load() }, 'Alerts changed · Refresh');
let seen = null;

const params = () => Object.fromEntries(Object.entries(f).filter(([, v]) => v !== ''));

async function load() {
  fresh.style.display = 'none';
  seen = null;  // the next event is the new baseline (our own acknowledgements included)
  // only what the user changed is theirs: a later default from an admin still reaches the rest
  const own = Object.fromEntries(Object.entries(f).filter(([k, v]) => v !== BASE[k]));
  prefs.set('alerts.filters', Object.keys(own).length ? own : undefined);
  selected.clear();
  let sum;
  let rows;
  try {
    [sum, rows] = await Promise.all([alertSummary(params()), alertList({ ...params(), limit: PAGE, offset })]);
  } catch (e) {
    clear(page).append(h('p', { class: 'error' }, e.message));
    return;
  }
  rememberAlerts(params(), offset, PAGE, rows, sum.total);  // the study pages step through it
  draw(sum, rows);
}

function select(label, key, options) {
  return h('label', { class: 'chk' }, label, ' ', h('select', { class: 'input', onchange: (e) => { f[key] = e.target.value; offset = 0; load(); } },
    options.map(([v, l]) => h('option', { value: v, selected: f[key] === v }, l))));
}

// The patient's studies behind a repeat / cumulative alert, as a sub-row under the alert.
async function toggleStudies(tr, a) {
  if (tr.nextElementSibling?.classList.contains('exposures')) { tr.nextElementSibling.remove(); return; }
  const cell = h('td', { colspan: 7 }, loading());
  const sub = h('tr', { class: 'exposures' }, cell);
  tr.after(sub);
  try {
    const list = (await alertStudies(a.id)).sort((x, y) => (x.time < y.time) - (x.time > y.time));  // most recent first
    const dose = (x) => [x.dlp != null ? `DLP ${num(x.dlp, 0)} mGy·cm` : null, x.ctdivol_max != null ? `CTDIvol ${num(x.ctdivol_max, 1)} mGy` : null,
      x.dap != null ? `DAP ${dap(x.dap)} ${dapUnit()}` : null, x.kar != null ? `Ka,r ${mgy(x.kar * 1000)} mGy` : null, x.effective_dose != null ? `E ≈ ${num(x.effective_dose, 1)} mSv` : null].filter(Boolean).join(' · ');
    cell.replaceChildren(h('div', { class: 'panel-scroll' }, h('table', { class: 'grid' }, h('tbody', {}, list.map((x) => h('tr', { class: x.current ? 'hot' : '' },
      h('td', { class: 'mono small' }, x.time.replace('T', ' ')), h('td', { class: 'mono' }, x.modality || ''),
      h('td', {}, h('a', { href: studyHref({ id: x.id }) }, x.description || x.modality), h('span', { class: 'muted small' }, x.device ? ` · ${x.device}` : '')),
      h('td', { class: 'r mono small' }, dose(x)), h('td', {}, x.current ? h('span', { class: 'tag warn' }, 'this alert') : '')))),
    )), h('div', { class: 'muted small' }, `${list.length} studies in the window, the one that raised the alert included.`));
  } catch (e) { cell.replaceChildren(h('span', { class: 'error' }, e.message)); }
}

// An incident record for the alert (cause, actions, outcome, reportable?): admin; the page that holds it opens.
async function investigate(a) {
  try { const r = await openIncident({ alert_id: a.id }); location.href = `incidents.html?id=${r.id}`; } catch (e) { toast(e.message); }
}

function draw(sum, rows) {
  const ackBar = h('div', { class: 'toolbar' });
  const note = h('input', { class: 'input', placeholder: 'note (e.g. reviewed with the radiologist, justified)', style: { flex: '1 1 320px' } });
  const ackBtn = h('button', { class: 'btn primary', type: 'button', disabled: true }, 'Acknowledge selected');
  const count = h('span', { class: 'muted small' });
  const refreshBar = () => {
    ackBtn.disabled = !selected.size;
    count.textContent = selected.size ? `${selected.size} selected` : '';
  };
  ackBtn.addEventListener('click', async () => {
    try {
      const r = await ackAlerts([...selected], note.value || null);
      toast(`${r.acknowledged} alerts acknowledged`);
      load();
    } catch (e) { toast(e.message); }
  });
  ackBar.append(note, h('span', { class: 'actions-end' }, count, ackBtn));

  const all = h('input', { type: 'checkbox', 'aria-label': 'Select all shown open alerts', onchange: (e) => {
    for (const r of rows) if (r.status === 'open') { if (e.target.checked) selected.add(r.id); else selected.delete(r.id); }
    body.querySelectorAll('input[type=checkbox]').forEach((c) => { c.checked = selected.has(Number(c.value)); });
    refreshBar();
  } });
  const body = h('tbody', {}, rows.map((a, ix) => h('tr', { class: a.level === 'alert' && a.status === 'open' ? 'hot' : '' },
    h('td', {}, a.status === 'open' ? h('input', { type: 'checkbox', value: a.id, onchange: (e) => {
      if (e.target.checked) selected.add(a.id); else selected.delete(a.id);
      refreshBar();
    } }) : ''),
    h('td', { class: 'mono small' }, (a.time || '').slice(0, 10), ' ', h('span', { class: 'phone-break' }, (a.time || '').slice(11))),
    h('td', {}, h('span', { class: `tag ${a.level}` }, a.kind)),
    h('td', { class: 'phone-wrap' }, h('a', { href: studyHref({ id: a.study_id }), onclick: () => markCurrent(ix) }, a.title), h('div', { class: 'muted small' }, a.rule_name),
      a.also?.length ? h('div', { class: 'muted small', title: 'Lower alerts of the same exam this one replaces' }, `also past: ${a.also.join(' · ')}`) : null,
      a.kind === 'REPEAT' || a.kind === 'CUMUL.' || a.kind === 'SAME EXAM' ? h('button', { class: 'btn ghost xs', type: 'button', onclick: (e) => toggleStudies(e.target.closest('tr'), a) }, 'All exposures ▾') : null,
      a.status === 'open' ? h('button', { class: 'btn ghost xs', type: 'button', title: 'Open an incident record for this alert (admin)', onclick: () => investigate(a) }, 'Investigate') : null),
    h('td', { class: 'mono' }, a.modality || ''),
    h('td', { class: 'r' }, h('span', { class: 'mono' }, a.value), h('div', { class: 'muted small' }, a.limit)),
    h('td', {}, a.status === 'open' ? h('span', { class: 'tag warn' }, 'open')
      : a.status === 'superseded' ? h('span', { class: 'tag', title: 'A higher level of the same alert was reached' }, 'superseded')
      : h('span', { title: a.ack_note || '' }, h('span', { class: 'tag ok' }, 'ack'), ` ${a.ack_by || ''} ${a.ack_at ? a.ack_at.slice(0, 10) : ''}`,
        a.ack_note ? h('div', { class: 'muted small' }, a.ack_note) : null)))));
  if (!rows.length) body.append(h('tr', {}, h('td', { colspan: 7, class: 'empty' }, 'No alert matches these filters.')));

  const rules = [['', 'all rules'], ...sum.by_rule.map((r) => [r.rule, `${r.name} (${r.n})`])];
  if (f.rule && !sum.by_rule.some((r) => r.rule === f.rule)) rules.push([f.rule, f.rule]);
  const dates = ['since', 'until'].map((k) => h('label', { class: 'chk' }, k, ' ', h('input', { class: 'input', type: 'date', value: f[k],
    onchange: (e) => { f[k] = e.target.value; offset = 0; load(); } })));
  const pager = h('div', { class: 'toolbar mt-2' },
    h('button', { class: 'btn', type: 'button', disabled: offset === 0, onclick: () => { offset = Math.max(0, offset - PAGE); load(); } }, '‹ Newer'),
    h('span', { class: 'muted small' }, `${num(offset + 1)}–${num(offset + rows.length)} of ${num(sum.total)}`),
    h('button', { class: 'btn', type: 'button', disabled: offset + rows.length >= sum.total, onclick: () => { offset += PAGE; load(); } }, 'Older ›'));

  append(clear(page), [
    h('div', { class: 'kpis drl-kpis' },
      h('div', { class: 'kpi' }, h('span', { class: 'code' }, f.status === 'all' ? 'All alerts' : `${f.status[0].toUpperCase()}${f.status.slice(1)}`), h('span', { class: 'v' }, num(sum.total)), h('span', { class: 'm' }, 'matching the filters')),
      h('div', { class: 'kpi' }, h('span', { class: 'code' }, 'Alert level'), h('span', { class: 'v' }, num(sum.by_level.alert || 0)), h('span', { class: 'm' }, 'severity “alert”')),
      h('div', { class: 'kpi' }, h('span', { class: 'code' }, 'Warnings'), h('span', { class: 'v' }, num(sum.by_level.warn || 0)), h('span', { class: 'm' }, 'severity “warn”')),
      sum.by_rule.slice(0, 3).map((r) => h('div', { class: 'kpi', title: r.name }, h('span', { class: 'code' }, r.rule), h('span', { class: 'v' }, num(r.n)), h('span', { class: 'm' }, r.name)))),
    h('div', { class: 'toolbar' },
      select('Status', 'status', [['open', 'open'], ['acknowledged', 'acknowledged'], ['superseded', 'superseded'], ['all', 'all']]),
      select('Rule', 'rule', rules),
      select('Level', 'level', [['', 'all'], ['alert', 'alert'], ['warn', 'warning']]),
      select('Modality', 'modality', [['', 'all'], ...groups.map((p) => [p.code, p.label])]),
      ...dates,
      h('a', { class: 'btn ghost', href: 'rules.html' }, 'Rules and notifications…'),
      ...defaultsActions('alerts', { admin: defaults.admin, prefKeys: ['alerts.filters'],
        current: () => ({ status: f.status, rule: f.rule, level: f.level, modality: f.modality }) }), fresh),
    f.status !== 'acknowledged' ? ackBar : null,
    h('div', { class: 'panel' }, h('div', { class: 'grid-scroll' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, h('th', {}, all), ['Study date', 'Kind', 'Study · rule', 'Mod.', 'Value · limit', 'Status'].map((c, i) => h('th', { class: i === 4 ? 'r' : '' }, c)))), body))),
    pager]);
}

load();
live(['alerts'], { alerts: (v) => {
  const key = JSON.stringify(v);
  if (seen !== null && key !== seen) fresh.style.display = '';
  seen = key;
} });
