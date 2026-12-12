// The patient's studies on the study page: earlier and later ones of the same patient (one
// patient record per national ID), this study among them, as an overview with each one's dose.
// GET /api/studies/{id}/patient-studies (a window around this study; `total` counts them all).

import './dx-data-grid.js';
import { h, panel, loading } from '../core/dom.js';
import { t } from '../core/i18n.js';
import { num, dap, dapUnit, mgy, mmss, dateTime } from '../core/format.js';
import { flagBars } from '../core/flags.js';
import { patientStudies, studyHref, studyLabel } from '../core/api.js';

/** Each study's own dose quantities, whichever it has: a mixed list has no single dose column. */
export function doseParts(s) {
  const parts = [];
  if (s.dlp_total != null) parts.push(`DLP ${num(s.dlp_total)} mGy·cm`);
  if (s.ctdivol_max != null) parts.push(`CTDIvol ${num(s.ctdivol_max, 1)} mGy`);
  if (s.dap_total != null) parts.push(`DAP ${dap(s.dap_total)} ${dapUnit()}`);
  if (s.kar_total != null) parts.push(`Ka,r ${mgy(s.kar_total * 1000)} mGy`);
  if (s.fluoro_time != null) parts.push(`fluoro ${mmss(s.fluoro_time)}`);
  if (s.agd_left != null || s.agd_right != null) {
    parts.push(`AGD L ${s.agd_left == null ? '—' : num(s.agd_left, 2)} / R ${s.agd_right == null ? '—' : num(s.agd_right, 2)} mGy`);
  }
  if (s.activity != null) parts.push(`${num(s.activity)} MBq`);
  return parts.join(' · ') || '—';
}

const COLUMNS = () => [
  { key: 'flag', srLabel: t('study.patient.alerts'), sortable: false, width: '42px', render: (s) => flagBars(s.flags) },
  { key: 'date', label: t('study.patient.date'), width: '150px', render: (s) => h('span', { class: 'mono' }, dateTime(s.date),
    s.current ? [' ', h('span', { class: 'tag info' }, t('study.patient.this'))] : null) },
  { key: 'modality', label: t('study.patient.modality'), width: '70px', render: (s) => s.modality_label || s.modality },
  { key: 'description', label: t('study.patient.description'), render: (s) => s.description || '—' },
  { key: 'device_name', label: t('study.patient.device'), render: (s) => s.device_name },
  { key: 'dose', label: t('study.patient.dose'), sortable: false, render: (s) => { const d = doseParts(s); return h('span', { class: 'mono', title: d }, d); } },
  { key: 'accession', label: t('study.patient.accession'), width: '140px',
    render: (s) => (s.current ? h('span', { class: 'mono' }, studyLabel(s)) : h('a', { class: 'mono', href: studyHref(s) }, studyLabel(s))) },
];

/** The panel, filled once the list arrives (the study page does not wait for it). */
export function patientStudiesPanel(s) {
  const body = h('div', { class: 'panel-body' }, loading());
  const host = panel(t('study.patient'), { id: 'h-ps' }, body);
  patientStudies(s.id).then((res) => {
    if (res.rows.filter((r) => !r.current).length === 0) {
      body.replaceChildren(h('p', { class: 'muted small m0' }, t('study.patient.none')));
      return;
    }
    const grid = h('dx-data-grid', { label: t('study.patient'), noun: t('study.patient.noun'), 'storage-key': 'grid.patient-studies' });
    grid.columns = COLUMNS();
    grid.setState({ sort: 'date', dir: 'desc', page: 1, size: 500 });
    grid.fetcher = async ({ sort, dir }) => {
      const rows = [...res.rows].sort((a, b) => (a[sort] < b[sort] ? -1 : a[sort] > b[sort] ? 1 : 0) * (dir === 'asc' ? 1 : -1));
      return { total: rows.length, rows };
    };
    grid.addEventListener('row-open', (e) => { if (!e.detail.current) location.href = studyHref(e.detail); });
    // the dose column follows the DAP unit switch; the listener goes with the panel
    const redraw = () => (grid.isConnected ? grid.reload() : document.removeEventListener('dx-unit-change', redraw));
    document.addEventListener('dx-unit-change', redraw);
    const more = res.total > res.rows.length && res.pseudo_id
      ? h('p', { class: 'muted small' }, t('study.patient.more').replace('{n}', num(res.rows.length)).replace('{total}', num(res.total)), ' ',
        h('a', { href: `studies.html?mod=all&q=${encodeURIComponent(`pid:${res.pseudo_id}`)}` }, t('study.patient.all')))
      : null;
    body.replaceWith(grid, ...(more ? [more] : []));
    grid.reload();
  }).catch((err) => {
    body.replaceChildren(h('p', { class: 'small m0' }, `${t('state.error')} `, h('span', { class: 'muted mono' }, err.message)));
  });
  return host;
}
