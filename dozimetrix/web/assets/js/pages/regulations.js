// Regulatory framework (Registers): the normative documents dozimetrix follows. The text (scope,
// summary, obligations) is in dozimetrix/seeds/regulations.toml; the code lists, bands, DRL sets and
// report layouts are read by the server from the seed files that already carry them
// (dozimetrix/regulations.py), so each is written once. Read-only.

import '../components/dx-shell.js';
import { registerTabs } from '../components/admin-tabs.js';
import { h, clear, section, pageHead, loading } from '../core/dom.js';
import { regulations, regulationCodes } from '../core/api.js';
import { dataTable, tag } from '../core/tables.js';
import { lang } from '../core/i18n.js';

const page = document.getElementById('page');
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
// Spec titles are { en, ro }; deadlines are rules ({ day, month } or { day, months_after_period }).
const txt = (v) => (v && typeof v === 'object' ? v[lang()] || v.en || Object.values(v)[0] : v);
const deadline = (d) => {
  if (!d || typeof d !== 'object') return d;
  if (d.month) return `${d.day} ${MONTHS[d.month - 1]} each year`;
  if (d.months_after_period) return `day ${d.day} of month ${d.months_after_period} after the period`;
  return '';
};
const tone = (status) => (status.startsWith('In force') ? 'ok' : 'info');

const dl = (pairs) => h('dl', { class: 'kv' }, pairs.filter(([, v]) => v)
  .flatMap(([k, v]) => [h('dt', {}, k), h('dd', { style: { 'text-align': 'left' } }, v)]));
const list = (items) => h('ul', {}, items.map((x) => h('li', {}, x)));

function codeList(sys) {
  const host = h('div', {});
  const det = h('details', {}, h('summary', {}, `${sys.name} · ${sys.codes} codes`), host);
  det.addEventListener('toggle', async () => {
    if (!det.open || host.childElementCount) return;
    host.append(loading());
    try {
      const rows = await regulationCodes(sys.key);
      clear(host).append(
        sys.source ? h('p', { class: 'muted small' }, sys.source) : '',
        dataTable([{ key: 'code', label: 'Code' }, { key: 'meaning', label: 'Meaning' },
          { key: 'chapter', label: 'Chapter' }, { key: 'modality', label: 'Mod.' },
          ...(rows.some((r) => r.from.length) ? [{ get: (r) => r.from.join(', '), label: 'From nomenclator codes' }] : []),
          ...(rows.some((r) => r.to.length) ? [{ get: (r) => r.to.join('; '), label: 'Leads to' }] : [])], rows));
    } catch (e) { clear(host).append(h('p', { class: 'error' }, e.message)); }
  });
  return det;
}

function tableModel(t) {
  const head = [['Kind', t.kind], ['Legal basis', t.legal], ['Authority', t.authority],
    ['Formats', (t.formats || []).join(', ')], ['Deadline', deadline(t.deadline)]];
  const body = [];
  if (t.note) body.push(h('p', { class: 'muted small' }, t.note));
  for (const s of t.sheets || []) {
    body.push(h('h4', {}, txt(s.title) || s.system || 'Sheet'), dl([
      ['Code list', s.system], ['Count bands', s.count_bands.join(' · ')], ['Mean bands', s.mean_bands.join(' · ')],
      ['By type', s.by_type ? 'yes' : ''],
      ['Quantities', s.quantities.map((q) => (q.unit ? `${q.label} (${q.unit})` : q.label)).join(', ')]]));
  }
  for (const f of t.families || []) {
    body.push(h('h4', {}, txt(f.title) || f.file), dl([['File', f.file], ['Code list', f.system],
      ['Columns', f.columns.join(' · ')],
      ['Sheets', f.sheets.map((s) => (s.codes.length ? `${s.name} (${s.codes.length} codes)` : s.name)).join(', ')]]));
  }
  if (t.columns?.length) body.push(dl([['Columns', t.columns.join(' · ')]]));
  if (t.rules?.length) body.push(dl([['Rules', t.rules.map((r) => `${r.name} = ${r.value}${r.article ? ` (${r.article})` : ''}`).join('; ')]]));
  return h('details', {}, h('summary', {}, txt(t.title) || t.id), dl(head), ...body);
}

function documentView(d) {
  const blocks = [
    // One line: the status tag stays beside the title (top), pushed to the right margin.
    pageHead(d.short, { sub: d.title_en || d.title, style: { 'flex-wrap': 'nowrap', 'align-items': 'flex-start' } },
      h('span', { style: { 'margin-left': 'auto', 'flex-shrink': '0', 'padding-top': '4px' } }, tag(d.status, tone(d.status)))),
    dl([['Title', d.title], ['Issuer', d.issuer], ['Published', d.published], ['In force since', d.in_force], ['Role', d.role]]),
    section('Scope', {}, h('p', {}, d.scope)),
    section('What it says', {}, list(d.summary || [])),
  ];
  if (d.responsibles?.length) blocks.push(section('Who is responsible', {}, list(d.responsibles)));
  if (d.chain) blocks.push(section('Reporting chain', {}, h('p', {}, d.chain)));
  if (d.obligations.length) {
    blocks.push(section('Obligations and where dozimetrix meets them', {}, dataTable([
      { key: 'article', label: 'Article' }, { key: 'what', label: 'Obligation', wrap: true }, { key: 'deadline', label: 'Deadline' },
      { get: (o) => (o.page ? h('a', { href: o.page }, o.page_label || o.page) : tag('not covered', 'warn')), label: 'In dozimetrix' }],
    d.obligations)));
  }
  if (d.classification?.length) {
    blocks.push(section('Exam codes: what protocols are mapped to', { sub: 'Per exam family, the list offered on Protocol mappings.' }, dataTable([
      { key: 'label', label: 'Exam family' }, { get: (c) => c.modalities.join(', '), label: 'Modalities' },
      { get: (c) => codeList({ key: c.system, name: c.name, codes: c.codes }), label: 'Exam codes' }], d.classification)));
  }
  if (d.systems.length) blocks.push(section('Code lists', {}, ...d.systems.map(codeList)));
  if (d.schemes.length) {
    blocks.push(section('Age and weight groups', {}, dataTable([
      { key: 'name', label: 'Scheme' }, { key: 'parameter', label: 'By' },
      { get: (s) => s.bands.join(' · '), label: 'Groups' }, { key: 'source', label: 'Source' }], d.schemes)));
  }
  if (d.reference_sets.length) {
    blocks.push(section('Reference levels', {}, dataTable([
      { get: (s) => h('a', { href: `drl-sets.html?set=${encodeURIComponent(s.key)}` }, s.name), label: 'Set' },
      { key: 'values', label: 'Values' }, { key: 'notes', label: 'Notes' }], d.reference_sets)));
  }
  if (d.tables.length) blocks.push(section('Report layouts', { sub: 'From the report specs; produced on Regulatory reports.' }, ...d.tables.map(tableModel)));
  return blocks;
}

async function render() {
  const busy = h('div', {}, loading());
  clear(page).append(registerTabs('regulations.html'), busy);
  let docs;
  try { docs = await regulations(); } catch (e) { clear(busy).append(h('p', { class: 'error' }, e.message)); return; }
  busy.remove();
  const wanted = new URLSearchParams(location.search).get('doc');
  let current = docs.find((d) => d.key === wanted) || docs[0];
  const host = h('div', {});
  const nav = h('nav', { class: 'tabs', 'aria-label': 'Documents' });
  const draw = () => {
    clear(nav).append(...docs.map((d) => h('a', {
      href: `?doc=${encodeURIComponent(d.key)}`, 'aria-current': d === current ? 'page' : false,
      onclick: (e) => { e.preventDefault(); current = d; history.replaceState(null, '', `?doc=${encodeURIComponent(d.key)}`); draw(); },
    }, d.short)));
    clear(host).append(...documentView(current));
  };
  page.append(nav, host);
  draw();
}

render();
