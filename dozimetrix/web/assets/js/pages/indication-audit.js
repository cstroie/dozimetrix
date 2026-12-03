// Indication audit (Admin): every request text that got an indication code, the most frequent
// first, with the code, the studies per status, where the text came from (HIS guideline item,
// HIS free text, DICOM) and the match score. A text that went to more than one code is the place
// to look first, unless the codes are the child and adult versions (the patient's age picks).
// Remapping a text codes every study with it, as on Indications.

import '../components/dx-shell.js';
import { adminTabs } from '../components/admin-tabs.js';
import { h, clear, loading, toast } from '../core/dom.js';
import { num } from '../core/format.js';
import { indicationAudit, decideIndication, codes } from '../core/api.js';
import { tag } from '../core/tables.js';

const page = document.getElementById('page');
const STATUS = { auto: ['matched', ''], confirmed: ['mapped', 'ok'], manual: ['by hand', 'info'], suggested: ['suggested', 'warn'] };
const SOURCE = { his_guide: 'HIS guideline', his_text: 'HIS text', dicom: 'DICOM', csv: 'CSV', manual: 'by hand' };
const host = h('div', {});
const filter = h('input', { class: 'input w-260', type: 'search', placeholder: 'Filter: text, code…', 'aria-label': 'Filter' });
const onlyMixed = h('input', { type: 'checkbox' });
const onlyWeak = h('input', { type: 'checkbox' });
let items = [];
let vocab = [];

function remap(it, cell) {
  if (!it.text) { toast('No text to map (coded by hand).'); return; }
  const input = h('input', { class: 'input', list: 'ind-codes', value: it.code, 'aria-label': 'Indication code', style: { width: '120px' } });
  const save = h('button', { class: 'btn xs primary', type: 'button' }, 'Save');
  save.addEventListener('click', async () => {
    const code = input.value.trim().toUpperCase();
    if (!vocab.some((c) => c.code === code)) { toast(`${code || 'Empty'}: not an indication code`); return; }
    save.disabled = true;
    try {
      const r = await decideIndication(it.text, code);
      toast(`${code}: ${r.studies} studies`);
      load();
    } catch (e) { toast(e.message); save.disabled = false; }
  });
  clear(cell).append(h('div', { class: 'row' }, input, save));
  input.focus();
}

function draw() {
  const f = filter.value.trim().toLowerCase();
  const rows = items.filter((it) => (!onlyMixed.checked || (it.other_codes.length && !it.age_pair))
    && (!onlyWeak.checked || (it.score_min != null && it.score_min < 0.9) || it.by_status.suggested)
    && (!f || [it.text, it.code, it.meaning].some((x) => (x || '').toLowerCase().includes(f))));
  const body = h('tbody');
  for (const it of rows) {
    const action = h('td', {});
    action.append(h('a', { href: `studies.html?q=${encodeURIComponent(`ind:${it.code}`)}` }, 'studies →'), ' ',
      h('button', { class: 'btn xs', type: 'button', onclick: () => remap(it, action) }, 'Remap'));
    body.append(h('tr', {},
      h('td', { class: 'r num' }, num(it.studies)),
      h('td', {}, it.text || h('span', { class: 'muted' }, '(by hand)')),
      h('td', {}, h('span', { class: 'mono' }, it.code), ` · ${it.meaning || ''}`),
      h('td', {}, Object.entries(it.by_status).map(([k, n]) => [tag(`${(STATUS[k] || [k])[0]}${Object.keys(it.by_status).length > 1 ? ` ${num(n)}` : ''}`, (STATUS[k] || [])[1] || ''), ' '])),
      h('td', { class: 'small' }, Object.entries(it.sources).map(([k, n]) => `${SOURCE[k] || k} ${num(n)}`).join(' · ')),
      h('td', { class: 'r num' }, it.score_min == null ? '' : h('span', { title: `mean ${it.score_mean}` }, num(it.score_min, 2))),
      h('td', { class: 'small' }, it.other_codes.length
        ? [tag(it.age_pair ? 'child / adult' : `+${it.other_codes.length}`, it.age_pair ? 'info' : 'warn'), ' ', it.other_codes.join(', ')]
        : ''),
      action));
  }
  if (!rows.length) body.append(h('tr', {}, h('td', { colspan: 8, class: 'empty' }, items.length ? 'Nothing matches.' : 'No study has an indication code yet.')));
  clear(host).append(
    h('div', { class: 'panel' }, h('div', { class: 'grid-scroll' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Studies', 'Request text', 'Code', 'Status', 'From', 'Score (min)', 'Same text also →', '']
        .map((c, i) => h('th', { class: i === 0 || i === 5 ? 'r' : '' }, c)))), body))),
    h('p', { class: 'muted small' }, `${rows.length} of ${items.length} texts (the 1000 most frequent). Matched: score ≥ 0.75; suggested: 0.5–0.75, shown on Indications, not used in statistics; mapped: a person decided.`));
}

async function load() {
  clear(host).append(loading());
  try {
    [items, vocab] = await Promise.all([indicationAudit(), vocab.length ? vocab : codes('ro-nom-indications')]);
    draw();
  } catch (e) { clear(host).append(h('p', { class: 'error' }, e.message)); }
}

filter.addEventListener('input', draw);
onlyMixed.addEventListener('change', draw);
onlyWeak.addEventListener('change', draw);
page.append(adminTabs('indication-audit.html'),
  h('div', { class: 'toolbar', style: { display: 'flex', gap: 'var(--sp-2)', 'flex-wrap': 'wrap', 'align-items': 'center' } },
    filter, h('label', { class: 'small' }, onlyMixed, ' only texts with conflicting codes'),
    h('label', { class: 'small' }, onlyWeak, ' only weak matches (score < 0.9 or suggested)'),
    h('a', { class: 'btn xs', href: 'indication-codes.html' }, 'Indication codes →')),
  h('p', { class: 'muted small' }, 'What every request text was coded as. Check the most frequent first; conflicting codes and weak matches are where a code may be wrong.'),
  h('datalist', { id: 'ind-codes' }), host);
load().then(() => {
  const dl = document.getElementById('ind-codes');
  dl.append(...vocab.map((c) => h('option', { value: c.code }, `${c.code} ${c.meaning}`)));
});
