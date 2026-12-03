// Mapping audit (Admin): every local text that got an exam code, the most frequent first, with
// the code, how many studies (radiography: exposures) it covers, whether a rule or a person
// decided, and the INSP and DRL codes that follow from it. A text that went to more than one code
// is the place to look first (or another field decided: radiography falls back to the study
// description, CT and fluoroscopy to the series protocols). The admin can remap a text here, as on
// Protocol mappings. Counted nightly; a remap recounts the family on the next visit.

import '../components/dx-shell.js';
import { adminTabs } from '../components/admin-tabs.js';
import { h, clear, loading, toast } from '../core/dom.js';
import { num } from '../core/format.js';
import { mappingAudit, decideMapping, isAdmin } from '../core/api.js';
import { FAMILIES, FIELD_LABEL, codeList, codeSelect } from '../components/exam-codes.js';
import { tag } from '../core/tables.js';

const page = document.getElementById('page');
const params = new URLSearchParams(location.search);
let family = FAMILIES[params.get('family')] ? params.get('family') : 'rx';
const admin = await isAdmin();
const SOURCE = { rule: ['rule', ''], person: ['person', 'ok'], both: ['rule + person', 'info'] };
// the studies list, filtered to this text and code (quotes dropped from the text: the query
// language has no escape for them)
const QKEY = { protocol: 'proto', study_description: 'desc' };

function studiesLink(it) {
  const [field, text] = Object.entries(it.texts).find(([, v]) => v && v.trim()) || [];
  const q = [`exam:${it.code}`];
  if (field && QKEY[field]) q.push(`${QKEY[field]}:"${text.replaceAll('"', '')}"`);
  return h('a', { href: `studies.html?q=${encodeURIComponent(q.join(' '))}` }, 'studies →');
}

function remap(it, cell) {
  const fields = Object.entries(it.texts).filter(([, v]) => v && v.trim());
  if (!fields.length) { toast('Nothing to map: this row has no text (another field decided).'); return; }
  const fieldSel = h('select', { class: 'input', 'aria-label': 'Text to map' },
    fields.map(([f, v]) => h('option', { value: f }, `${FIELD_LABEL[f] || f}: ${v}`)));
  const fam = family;
  codeList(fam).then((list) => {
    const codeSel = codeSelect(list);
    codeSel.value = it.code;
    const save = h('button', { class: 'btn xs primary', type: 'button' }, 'Save');
    save.addEventListener('click', async () => {
      if (!codeSel.value) { toast('Choose an exam code first'); return; }
      save.disabled = true;
      try {
        const r = await decideMapping(fam, fieldSel.value, it.texts[fieldSel.value], codeSel.value);
        toast(`${r.studies_reclassified} studies reclassified as ${codeSel.value}`);
        load();
      } catch (e) { toast(e.message); save.disabled = false; }
    });
    clear(cell).append(h('div', { class: 'row' }, fieldSel, codeSel, save));
  }).catch((e) => toast(e.message));
}

const host = h('div', {});
const filter = h('input', { class: 'input w-260', type: 'search', placeholder: 'Filter: text, code…', 'aria-label': 'Filter' });
const onlyMixed = h('input', { type: 'checkbox' });
let data = null;

function draw() {
  if (!data) return;
  const f = filter.value.trim().toLowerCase();
  const rows = data.items.filter((it) => (!onlyMixed.checked || it.other_codes.length)
    && (!f || [...Object.values(it.texts), it.code, it.meaning].some((x) => (x || '').toLowerCase().includes(f))));
  const unit = data.items[0]?.unit || (family === 'rx' ? 'exposures' : 'studies');
  const body = h('tbody');
  for (const it of rows) {
    const texts = Object.entries(it.texts).filter(([, v]) => v && v.trim());
    const action = h('td', {});
    action.append(studiesLink(it), admin ? ' ' : '',
      admin ? h('button', { class: 'btn xs', type: 'button', onclick: () => remap(it, action) }, 'Remap') : '');
    body.append(h('tr', {},
      h('td', { class: 'r num' }, num(it.count)),
      h('td', {}, texts.length ? texts.map(([k, v]) => h('div', {}, h('span', { class: 'muted small' }, `${FIELD_LABEL[k] || k}: `), v))
        : h('span', { class: 'muted', title: 'Classified from another field (series protocols, study description)' }, '(no text)')),
      h('td', {}, h('span', { class: 'mono' }, it.code), ` · ${it.meaning || ''}`),
      h('td', {}, tag(...SOURCE[it.source])),
      h('td', { class: 'small' }, it.other_codes.length
        ? h('span', { title: 'The same text also went to these codes: another field decided, or the mapping is inconsistent' }, tag(`+${it.other_codes.length}`, 'warn'), ' ', it.other_codes.slice(0, 6).join(', '), it.other_codes.length > 6 ? '…' : '')
        : ''),
      h('td', { class: 'small mono' }, it.leads_to.join('; ')),
      action));
  }
  if (!rows.length) body.append(h('tr', {}, h('td', { colspan: 7, class: 'empty' }, data.items.length ? 'Nothing matches.' : 'No local study of this kind has an exam code yet.')));
  clear(host).append(
    h('div', { class: 'panel' }, h('div', { class: 'grid-scroll' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, [unit[0].toUpperCase() + unit.slice(1), 'Local text', 'Exam code', 'Decided by', 'Same text also →', 'Leads to', '']
        .map((c, i) => h('th', { class: i === 0 ? 'r' : '' }, c)))), body))),
    h('p', { class: 'muted small' }, `${rows.length} of ${data.items.length} texts (the 500 most frequent) · counted ${data.counted_at.replace('T', ' ').slice(0, 16)}, recounted nightly and after a remap.`));
}

async function load() {
  clear(host).append(loading('Counting… (radiography can take a few seconds)'));
  history.replaceState(null, '', `?family=${family}`);
  const fam = family;
  try { const r = await mappingAudit(fam); if (fam === family) { data = r; draw(); } } catch (e) { clear(host).append(h('p', { class: 'error' }, e.message)); }
}

const famBtns = Object.entries(FAMILIES).map(([k, label]) => h('button', {
  type: 'button', 'aria-pressed': String(k === family), dataset: { fam: k },
  onclick: () => { family = k; famBtns.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.fam === k))); load(); },
}, label));
filter.addEventListener('input', draw);
onlyMixed.addEventListener('change', draw);
page.append(adminTabs('mapping-audit.html'),
  h('div', { class: 'toolbar', style: { display: 'flex', gap: 'var(--sp-2)', 'flex-wrap': 'wrap', 'align-items': 'center' } },
    h('span', { class: 'seg' }, famBtns), filter,
    h('label', { class: 'small' }, onlyMixed, ' only texts that went to more than one code')),
  h('p', { class: 'muted small' }, 'What every local text was mapped to. Check the most frequent first; texts that went to several codes are where a mapping may be wrong.'),
  host);
load();
