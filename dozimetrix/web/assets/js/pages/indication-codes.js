// Indication codes (Admin): the ro-nom-indications list, chapter by chapter, with how many studies
// carry each code and how it was found. Statistics count matched, mapped and by-hand codes;
// suggested ones are shown here, not used. Read-only: texts are coded on Indications.

import '../components/dx-shell.js';
import { adminTabs } from '../components/admin-tabs.js';
import { h, clear, loading } from '../core/dom.js';
import { num } from '../core/format.js';
import { indicationRegistry } from '../core/api.js';
import { tag } from '../core/tables.js';

const page = document.getElementById('page');
const STATUS = [['auto', 'matched', ''], ['confirmed', 'mapped', 'ok'], ['manual', 'by hand', 'info'], ['suggested', 'suggested', 'warn']];

async function render() {
  const busy = h('div', {}, loading());
  page.append(adminTabs('indication-codes.html'), busy);
  let rows;
  try { rows = await indicationRegistry(); } catch (e) { clear(busy).append(h('p', { class: 'error' }, e.message)); return; }
  busy.remove();
  const filter = h('input', { class: 'input w-260', type: 'search', placeholder: 'Filter: code, meaning, chapter…', 'aria-label': 'Filter' });
  const onlyUsed = h('input', { type: 'checkbox' });
  const host = h('div', {});
  const used = rows.filter((r) => r.used).length;
  const studies = rows.reduce((a, r) => a + r.used, 0);
  const draw = () => {
    const f = filter.value.trim().toLowerCase();
    const shown = rows.filter((r) => (!onlyUsed.checked || r.used || r.suggested)
      && (!f || [r.code, r.meaning, r.chapter].some((x) => (x || '').toLowerCase().includes(f))));
    const body = h('tbody');
    let last = null;
    for (const r of shown) {
      if (r.chapter !== last) {
        last = r.chapter;
        body.append(h('tr', { class: 'group-start' }, h('th', { colspan: 5, scope: 'rowgroup', style: { 'text-align': 'left' } }, r.chapter || '—')));
      }
      body.append(h('tr', {},
        h('td', { class: 'mono' }, r.code),
        h('td', {}, r.meaning),
        h('td', { class: 'r num' }, r.used ? num(r.used) : ''),
        h('td', {}, STATUS.filter(([k]) => r.by_status[k]).map(([k, label, tone]) => [tag(`${label} ${num(r.by_status[k])}`, tone), ' '])),
        h('td', {}, r.used ? h('a', { href: `studies.html?q=${encodeURIComponent(`ind:${r.code}`)}` }, 'studies →') : '')));
    }
    clear(host).append(h('div', { class: 'panel' }, h('div', { class: 'grid-scroll' }, h('table', { class: 'grid' },
      h('thead', {}, h('tr', {}, ['Code', 'Indication', 'Studies', 'How it was found', ''].map((c, i) => h('th', { class: i === 2 ? 'r' : '' }, c)))),
      body))));
  };
  filter.addEventListener('input', draw);
  onlyUsed.addEventListener('change', draw);
  page.append(
    h('div', { class: 'toolbar', style: { display: 'flex', gap: 'var(--sp-2)', 'flex-wrap': 'wrap', 'align-items': 'center' } },
      filter, h('label', { class: 'small' }, onlyUsed, ' only codes in use'),
      h('a', { class: 'btn xs', href: 'indication-audit.html' }, 'Audit the texts →')),
    h('p', { class: 'muted small' }, `${used} of ${rows.length} codes in use, on ${num(studies)} studies. Studies count matched, mapped and by-hand codes; suggested ones are not used in statistics. The list is dozimetrix/seeds/codes/ro-nom-indications.csv.`),
    host);
  draw();
}

render();
