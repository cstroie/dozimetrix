// Settings (admin): what is the same for the whole site. The first card is editable and kept in
// the database, so a change applies without a restart (and is audit-logged): the site name and
// code, the web address people open Dozimetrix at (links in notifications), how long the DICOM
// spool keeps failed and archived objects. Below, read-only, what is set in dozimetrix.toml and
// needs a restart to change.

import '../components/dx-shell.js';
import { adminTabs } from '../components/admin-tabs.js';
import { h, clear, section, toast } from '../core/dom.js';
import { siteSettings, saveSiteSettings, packInfo, savePack, dropCache } from '../core/api.js';
import { CATEGORIES, applyFlagColors, flagLegend } from '../core/flags.js';

const page = document.getElementById('page');
const field = (label, input, hint, cls = '') => h('label', { class: `field ${cls}` }, label, input,
  hint ? h('span', { class: 'muted small' }, hint) : null);
const from = (f, what) => (f.source === 'toml' ? `from dozimetrix.toml${what ? `: ${what}` : ''}` : f.source === 'ui' ? 'set here' : '');

function editable(s) {
  const name = h('input', { class: 'input', type: 'text', maxlength: 255, value: s.site.name || '' });
  const code = h('input', { class: 'input mono', type: 'text', maxlength: 32, value: s.site.code || '' });
  const url = h('input', { class: 'input', type: 'text', value: s.base_url.value || '', placeholder: 'the address people use to open Dozimetrix' });
  const days = h('input', { class: 'input num-input', type: 'number', min: 0, max: 3650, step: 1, value: s.spool_retention_days.value ?? 0 });
  const idYears = h('input', { class: 'input num-input', type: 'number', min: 0, max: 100, step: 1, value: s.identifier_retention_years?.value ?? 0 });
  const save = h('button', { class: 'btn primary', type: 'button' }, 'Save');
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      const body = { name: name.value, code: code.value, base_url: url.value, spool_retention_days: days.value === '' ? null : Number(days.value),
        identifier_retention_years: idYears.value === '' ? 0 : Number(idYears.value) };
      const r = await saveSiteSettings(body);
      toast(Object.keys(r.changes).length ? `Saved: ${Object.keys(r.changes).join(', ')}` : 'No change');
      render();
    } catch (e) { toast(e.message); save.disabled = false; }
  });
  return h('div', { class: 'panel form-card', },
    h('div', { class: 'fields' },
      field('Site name', name, 'the institution this installation belongs to', 'wide'),
      field('Site code', code, 'up to 32 letters or digits, no spaces'),
      field('Web address', url, `${from(s.base_url) || 'not set'}: where people open Dozimetrix; notifications link to a study here`, 'wide'),
      field('Keep failed and archived DICOM objects (days)', days,
        `0 keeps everything · ${from(s.spool_retention_days, `${s.spool_retention_days.toml} days`)} · the receiver prunes hourly`, 'wide'),
      field('Remove patient identifiers after (years without a new study)', idYears,
        '0 keeps them · 5 to 100 · the nightly maintenance removes the ID, name, birth date and accession numbers; doses, age, sex and the pseudonym stay. The period is the controller’s decision under national law (docs/compliance.md).', 'wide')),
    h('div', { class: 'row' }, save));
}

// Alert flag colours: one per category; empty = the theme's default (tuned for light and dark).
function flagColors(s) {
  const set = { ...(s.alert_colors?.value || {}) };
  const theme = (k) => getComputedStyle(document.documentElement).getPropertyValue(`--flag-${k}`).trim();
  const legend = h('span', {});
  const redraw = () => { applyFlagColors(set); legend.replaceChildren(flagLegend()); };
  const rows = CATEGORIES.map((c) => {
    const pick = h('input', { type: 'color', value: set[c.key] || '#000000' });
    const reset = h('button', { class: 'btn xs ghost', type: 'button' }, 'Default');
    const state = h('span', { class: 'muted small' });
    const sync = () => {
      if (!set[c.key]) { applyFlagColors({ ...set }); pick.value = /^#[0-9a-f]{6}$/i.test(theme(c.key)) ? theme(c.key) : '#000000'; }
      state.textContent = set[c.key] ? `set here: ${set[c.key]}` : 'theme default';
      reset.disabled = !set[c.key];
    };
    pick.addEventListener('input', () => { set[c.key] = pick.value; redraw(); sync(); });
    reset.addEventListener('click', () => { delete set[c.key]; redraw(); sync(); });
    queueMicrotask(sync);
    return h('div', { class: 'row', style: { gap: 'var(--sp-2)', 'align-items': 'center' } },
      pick, h('strong', {}, c.label), h('span', { class: 'muted small' }, c.hint), h('span', { class: 'spacer' }), state, reset);
  });
  const save = h('button', { class: 'btn primary', type: 'button' }, 'Save colours');
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      const r = await saveSiteSettings({ alert_colors: set });
      dropCache?.();
      toast(Object.keys(r.changes).length ? 'Saved: every page uses these colours from the next load' : 'No change');
    } catch (e) { toast(e.message); }
    save.disabled = false;
  });
  redraw();
  return h('div', { class: 'panel form-card', style: { display: 'grid', gap: 'var(--sp-2)', 'grid-template-columns': 'minmax(0, 1fr)' } },
    h('div', { class: 'muted small' }, 'The colour says what kind of flag; an alert also puts a thin frame round the study\'s row, a warning does not. A colour set here applies to both the light and the dark theme.'),
    ...rows, h('div', { class: 'row', style: { gap: 'var(--sp-3)', 'align-items': 'center' } }, legend, h('span', { class: 'actions-end' }, save)));
}

const POPULATION = { paediatric: 'Children only', mixed: 'Children and adults', adult: 'Adults only' };

function packCard(p) {
  const pack = h('input', { class: 'input', type: 'text', value: p.active.name_en, readonly: true });
  const pop = h('select', { class: 'input' }, p.populations.map((x) => h('option', { value: x, selected: x === p.population }, POPULATION[x] || x)));
  const save = h('button', { class: 'btn primary', type: 'button' }, 'Save');
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      const r = await savePack({ population: pop.value });
      toast(Object.keys(r.changes).length ? `Saved: ${Object.keys(r.changes).join(', ')} (reload the other open pages)` : 'No change');
      render();
    } catch (e) { toast(e.message); save.disabled = false; }
  });
  const a = p.active;
  const what = a.drl_system
    ? `national DRLs ${a.drl_label}, national reports and regulations of ${a.name_en}`
    : 'European and ICRP references only: no national DRLs, reports or patient-ID parsing';
  return h('div', { class: 'panel form-card' },
    h('div', { class: 'fields' },
      field('Country pack', pack, `${what}. Chosen at install; it cannot be changed.`, 'wide'),
      field('Patients examined', pop, `sets the default age groups (now ${p.age_scheme}); "Adults only" hides the paediatric pages and checks`, 'wide')),
    h('div', { class: 'row' }, save));
}

function readOnly(d) {
  const list = (v) => (Array.isArray(v) ? (v.length ? v.join(', ') : 'any') : String(v ?? '—'));
  const groups = [
    ['Program', [['Version', d.version], ['Configuration file', d.config_file || 'none found: built-in defaults']]],
    ['Database', [['Server', `${d.database.driver}${d.database.host ? ` on ${d.database.host}` : ''}`], ['Name', d.database.name]]],
    ['DICOM receiver', [['AE title', d.dicom.aet], ['Port', d.dicom.port], ['Listens on', d.dicom.bind], ['Allowed callers (toml)', list(d.dicom.allowed_aets)]]],
    ['Web server', [['Listens on', d.web.listen], ['Trusted proxies', list(d.web.trusted_proxies)], ['Allowed hosts', list(d.web.allowed_hosts)],
      ['Secure cookies (HTTPS only)', d.web.secure_cookies ? 'yes' : 'no'], ['Session length', `${d.web.session_hours} h`], ['Upload limit', `${d.web.max_upload_mb} MB`]]],
    ['Folders', [['Data', d.paths.data_dir], ['DICOM spool', d.paths.spool_dir], ['Site secret', d.paths.secret_file], ['Report specs', d.paths.specs_dir], ['Plugins', d.paths.plugins_dir]]],
  ];
  const body = h('tbody');
  for (const [title, rows] of groups) {
    body.append(h('tr', {}, h('th', { colspan: 2, class: 'muted small', style: { 'text-align': 'left', 'padding-top': 'var(--sp-3)' } }, title)));
    for (const [k, v] of rows) body.append(h('tr', {}, h('td', {}, k), h('td', { class: 'mono' }, String(v ?? '—'))));
  }
  return h('div', { class: 'panel', style: { padding: 'var(--sp-3)' } }, h('div', { class: 'grid-scroll' }, h('table', { class: 'grid kv-grid' }, body)));
}

async function render() {
  clear(page).append(adminTabs('settings.html'));
  let s;
  let p;
  try { [s, p] = await Promise.all([siteSettings(), packInfo()]); } catch (e) { page.append(h('p', { class: 'error' }, e.message)); return; }
  page.append(h('div', { class: 'flow-sections' },
    section('Site', { sub: 'Kept in the database: a change applies at once, without a restart.' }, editable(s)),
    section('Alert flag colours', { sub: 'The bars beside a study in the lists: one per kind of alert.' }, flagColors(s)),
    section('Country and patients', { sub: 'Which national regulations apply, and whether the site examines children.' }, packCard(p)),
    section('Deployment', { sub: 'Set in dozimetrix.toml on the server; a change needs a restart of the service. Shown here so nobody has to open the file to check.' },
      readOnly(s.deployment))));
}

render();
