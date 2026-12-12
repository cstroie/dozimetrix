// Server-side statistics panels for the charts workspace (any modality).
// The workspace query applies, plus the panel's modality. Percentiles come from
// GET /api/stats (type-7 quantiles, the same numbers as exports and reports); the
// "vs DRL" panel uses GET /api/drl/compare.

import { baseOption } from '../components/dx-chart.js';
import { h, esc } from '../core/dom.js';
import { num, smart, dapUnit, DAP_UNITS } from '../core/format.js';
import { stats, drlCompare, sizeBands } from '../core/api.js';
import { pack, drlSets, defaultSet } from '../core/pack.js';

export const SERVER_TYPES = {
  sbox: 'Boxplot (server)', sbar: 'Median / mean bars (server)', strend: 'Trend (server)',
  shist: 'Histogram (server)', sdrl: 'Median vs DRL (server)',
  ssize: 'Dose by size band, all protocols (server)',
};

const MODALITIES = { CT: 'CT', 'DX,CR': 'Radiography DX + CR', DX: 'Radiography DX', CR: 'Radiography CR', RF: 'Fluoroscopy RF', XA: 'Angiography XA', MG: 'Mammography', NM: 'Nuclear medicine', PT: 'PET' };
const METRICS = {
  CT: { dlp_total: 'DLP study total', ctdivol_max: 'CTDIvol max', dlp: 'DLP per series', ctdivol: 'CTDIvol per series', scan_length: 'Scan length' },
  DX: { dap: 'DAP per exposure', dap_total: 'DAP study total', kvp: 'kVp', mas: 'mAs', ei: 'Exposure index', di: 'Deviation index', exposures: 'Exposures per study' },
  RF: { dap_total: 'DAP total', kar_total: 'Ka,r total', fluoro_time: 'Fluoroscopy time', dap_fluoro: 'DAP fluoroscopy', dap_acq: 'DAP acquisition' },
  MG: { agd: 'AGD per view', agd_breast: 'AGD per breast', thickness: 'Compressed thickness', force: 'Compression force', kvp: 'kVp', mas: 'mAs' },
  NM: { activity: 'Administered activity', activity_kg: 'Activity per kg' },
};
METRICS.CR = METRICS.DX;
METRICS['DX,CR'] = METRICS.DX;
METRICS.PT = METRICS.NM;
METRICS.XA = { ...METRICS.RF, psd: 'Peak skin dose (estimate)' };
const DIMS = { exam: 'Exam', device: 'Device', age_band: 'Age group', weight_band: 'Weight group', ref_group: 'ICRP 135 group', view: 'Projection', protocol: 'Protocol (raw)', sex: 'Sex', indication: 'Clinical indication', year: 'Year' };
const PERIODS = { month: 'Month', quarter: 'Quarter', year: 'Year' };
const P = await pack();
// the OMS 838/2025 exam list and its age groups are the shared exam grid; "national" only
// where the country pack makes them so
const NAT = P.active.drl_system === 'ro-drl-ms838-2025';
const SYSTEMS = { '': 'Local nomenclator', 'ro-drl-ms838-2025': NAT ? 'National DRL exams' : 'DRL exam groups', 'ec-rp185': 'RP 185 exams' };
const AGE = { 'ro-drl-age': `${NAT ? 'National ' : ''}1–4/5–9/10–14/15+`, 'rp185-head-age': 'RP 185 head', 'ext-head-age': 'RP 185 head + adults' };
const DRL_SETS = drlSets(P);
const SET = defaultSet(P);
const TOPS = { all: 'All', 5: '5', 8: '8', 10: '10', 16: '16', 20: '20', 30: '30', 50: '50' };
/** How many groups a panel charts: its Top option, else the panel's default. */
const topOf = (cfg, dflt) => (cfg.top === 'all' ? Infinity : Number(cfg.top) || dflt);
const DEFAULT_TOP = 10;  // every Top-N panel starts with 10, never with all
const topSelect = (cfg, select, update) => select('Top', String(cfg.top || DEFAULT_TOP), TOPS, (v) => update({ top: v }));

let localDevices = [];
let dxDevices = [];
/** The units of the "dose by size band" panel (the charts page hands over its device list). */
export function setDevices(list) {
  localDevices = (list || []).filter((d) => d.origin !== 'external');
  dxDevices = localDevices.filter((d) => ['DX', 'CR'].includes(d.modality));
}
/** Radiography reads the band in the protocol name; every other modality bands the patient. */
const isRx = (cfg) => ['DX', 'CR', 'DX,CR'].includes(cfg.modality || 'DX');
const modDevices = (cfg) => (isRx(cfg) ? dxDevices : localDevices.filter((d) => (cfg.modality || '').split(',').includes(d.modality)));

export function defaultsFor(type) {
  if (type === 'ssize') return { type, modality: 'DX', metric: 'dap', devices: null, anatomies: null, kind: 'weight', other: 'hide', min_n: 3, span: 'XL' };
  return { type, modality: 'CT', metric: 'dlp_total', by: type === 'strend' ? 'month' : 'exam', series: type === 'strend' ? 'exam' : '',
    system: '', age_scheme: P.age_scheme, set: SET, stat: 'median', min_n: 5, span: 'M' };
}

/** Options row for a server panel. `select(label, value, options, onChange)` comes from charts.js. */
export function serverOptions(cfg, update, select) {
  const mod = cfg.modality || 'CT';
  const metrics = METRICS[mod];
  if (cfg.type === 'ssize' && !isRx(cfg)) {
    const devs = sizeDevices(cfg);
    return [multiSelect('Devices', modDevices(cfg).map((d) => ({ value: d.id, label: d.display_name })), devs, (v) => update({ devices: v })),
      h('span', { class: 'anat-slot' }),  // the region picker: its list comes with the data (mountControls)
      select('Metric', metrics[cfg.metric] ? cfg.metric : Object.keys(metrics)[0], metrics, (v) => update({ metric: v })),
      select('Size band', cfg.kind || 'weight', { weight: 'Weight (kg)', age: 'Age' }, (v) => update({ kind: v })),
      select('Min n', String(cfg.min_n ?? 3), { 1: '1', 3: '3', 5: '5', 10: '10', 20: '20' }, (v) => update({ min_n: Number(v) }))];
  }
  if (cfg.type === 'ssize') {
    const devs = sizeDevices(cfg);
    return [multiSelect('Devices', dxDevices.map((d) => ({ value: d.id, label: d.display_name })), devs, (v) => update({ devices: v, anatomies: v.length > 1 && cfg.anatomies?.length > 1 ? cfg.anatomies.slice(0, 1) : cfg.anatomies })),
      h('span', { class: 'anat-slot' }),  // the anatomy picker: its list comes with the data (mountControls)
      select('Size band', cfg.kind || 'weight', { weight: 'Weight (kg)', age: 'Age' }, (v) => update({ kind: v })),
      select('Other bands', cfg.other || 'hide', { hide: 'Hide', reband: 'Re-band from the patient', keep: 'Keep as named' }, (v) => update({ other: v })),
      select('Min n', String(cfg.min_n ?? 3), { 1: '1', 3: '3', 5: '5', 10: '10', 20: '20' }, (v) => update({ min_n: Number(v) }))];
  }
  const out = [select('Modality', mod, MODALITIES, (v) => update({ modality: v, metric: Object.keys(METRICS[v])[0] }))];
  if (cfg.type === 'sdrl') {
    out.push(select('Reference', (DRL_SETS[cfg.set] ? cfg.set : SET), DRL_SETS, (v) => update({ set: v })));
    out.push(topSelect(cfg, select, update));
    // groups with fewer patients are left out (a few studies make a ratio, not a practice)
    out.push(select('Min n', String(cfg.drl_min_n ?? 1), { 1: '1', 5: '5', 10: '10', 20: '20', 30: '30' }, (v) => update({ drl_min_n: Number(v) })));
    return out;
  }
  out.push(select('Metric', metrics[cfg.metric] ? cfg.metric : Object.keys(metrics)[0], metrics, (v) => update({ metric: v })));
  if (cfg.type === 'strend') out.push(select('Period', cfg.by || 'month', PERIODS, (v) => update({ by: v })));
  else if (cfg.type !== 'shist') out.push(select('Group by', cfg.by || 'exam', DIMS, (v) => update({ by: v })));
  out.push(select(cfg.type === 'shist' ? 'Split by' : 'Series', cfg.series || '', { '': '—', ...DIMS }, (v) => update({ series: v })));
  if ([cfg.by, cfg.series].includes('exam')) out.push(select('Exams', cfg.system || '', SYSTEMS, (v) => update({ system: v })));
  if ([cfg.by, cfg.series].includes('age_band')) out.push(select('Age groups', cfg.age_scheme || P.age_scheme, AGE, (v) => update({ age_scheme: v })));
  if (cfg.type === 'sbar' || cfg.type === 'strend') out.push(select('Stat', cfg.stat || 'median', { median: 'Median', mean: 'Mean', p75: 'P75' }, (v) => update({ stat: v })));
  if (cfg.type !== 'shist') out.push(topSelect(cfg, select, update));
  out.push(select('Min n', String(cfg.min_n ?? 5), { 1: '1', 5: '5', 10: '10', 20: '20' }, (v) => update({ min_n: Number(v) })));
  return out;
}

function query(cfg, q) {
  return `modality:${cfg.modality || 'CT'} ${q || ''}`.trim();
}

function unitLabel(u) {
  return { 'mGy.cm': 'mGy·cm', 'Gy.cm2': 'Gy·cm²', 'mGy.cm2': 'mGy·cm²', 'µGy.m2': 'µGy·m²', 'mA.s': 'mAs', 1: '' }[u] ?? u;
}

/** Stored units → shown units: DAP in the user's unit (mGy·cm² by default), Ka,r in mGy.
 *  [factor, shown unit code] for a stored unit code, or null when shown as stored. */
function shownUnit(u) {
  if (u === 'Gy') return [1000, 'mGy'];
  if (u === 'Gy.cm2') { const d = dapUnit(); return [DAP_UNITS[d].factor, d.replace('·', '.').replace('²', '2')]; }
  return null;
}
const scaleKeys = (o, keys, f) => { for (const k of keys) if (typeof o[k] === 'number') o[k] *= f; };
const STAT_KEYS = ['mean', 'sd', 'p25', 'median', 'p75', 'min', 'max'];

/** /api/stats: every dose value (and the histogram edges) in the shown unit, at one place. */
function toShown(res) {
  const s = shownUnit(res.unit);
  if (!s) return res;
  const [f, unit] = s;
  for (const g of res.groups) scaleKeys(g, STAT_KEYS, f);
  if (res.overall) scaleKeys(res.overall, STAT_KEYS, f);
  if (res.bins) res.bins = res.bins.map((v) => v * f);
  res.unit = unit;
  return res;
}

/** Fetch and build: resolves to { title, option(th), csv, summary } */
export async function buildServer(cfg, q, devColor) {
  if (cfg.type === 'sdrl') return buildDrl(cfg, q);
  if (cfg.type === 'ssize') return isRx(cfg) ? buildSize(cfg, q) : buildSizeStats(cfg, q);
  const mod = cfg.modality || 'CT';
  const metric = METRICS[mod][cfg.metric] ? cfg.metric : Object.keys(METRICS[mod])[0];
  const dims = cfg.type === 'shist' ? [cfg.series].filter(Boolean) : [cfg.by || 'exam', cfg.series].filter(Boolean);
  const res = toShown(await stats({ q: query(cfg, q), metric, by: [...new Set(dims)].join(','), system: cfg.system || undefined,
    age_scheme: cfg.age_scheme || P.age_scheme, bins: cfg.type === 'shist' ? 24 : 0, min_n: cfg.min_n ?? 5 }));
  const unit = unitLabel(res.unit);
  const [d1, d2] = res.group_by;
  const lab = (g, d) => (d ? (g.label[d] ?? g.key[d] ?? '—') : 'all');
  const stat = cfg.stat || 'median';
  const csv = [[...res.group_by, 'n', 'n_studies', 'mean', 'p25', 'median', 'p75', 'min', 'max']]
    .concat(res.groups.map((g) => [...res.group_by.map((d) => lab(g, d)), g.n, g.n_studies, g.mean, g.p25, g.median, g.p75, g.min, g.max]));
  const summary = res.groups.map((g) => ({ label: res.group_by.map((d) => lab(g, d)).join(' · '), n: g.n, median: g.median, p75: g.p75, mean: g.mean }));
  const title = `${res.label} (${unit || '1'}) · ${MODALITIES[mod]}${d1 ? ` by ${(DIMS[d1] || PERIODS[d1] || d1).toLowerCase()}` : ''}${d2 ? ` × ${(DIMS[d2] || d2).toLowerCase()}` : ''} · n ${num(res.n)}`;

  // categories (first dimension) ordered as the server sorted them (bands in order), top N by n
  const cats = [];
  const catN = new Map();
  for (const g of res.groups) {
    const c = lab(g, d1);
    if (!catN.has(c)) { cats.push(c); catN.set(c, 0); }
    catN.set(c, catN.get(c) + g.n);
  }
  const isTime = ['month', 'quarter', 'year'].includes(d1);
  let shown = isTime ? cats : cats.filter((c) => catN.get(c) >= (cfg.min_n ?? 5));
  const banded = ['age_band', 'weight_band', 'ref_group'].includes(d1);
  const limit = topOf(cfg, banded ? Infinity : DEFAULT_TOP);  // a time axis is not cut; bands keep their own order
  if (cfg.type !== 'strend' && cfg.type !== 'shist' && shown.length > limit) {
    if (banded) { const keep = new Set([...shown].sort((a, b) => catN.get(b) - catN.get(a)).slice(0, limit)); shown = shown.filter((c) => keep.has(c)); }
    else shown = [...shown].sort((a, b) => catN.get(b) - catN.get(a)).slice(0, limit);
  }
  let serNames = d2 ? [...new Set(res.groups.map((g) => lab(g, d2)))] : ['all'];
  const order = res.orders?.[d2];
  if (order) serNames = [...order.filter((x) => serNames.includes(x)), ...serNames.filter((x) => !order.includes(x))];
  const pick = (c, s) => res.groups.find((g) => lab(g, d1) === c && (!d2 || lab(g, d2) === s));
  const color = (th, i) => th.devices[i % th.devices.length];
  const nSeries = d2 ? new Set(res.groups.map((g) => lab(g, d2))).size : 0;
  const truncated = cfg.type === 'strend' ? (nSeries > topOf(cfg, DEFAULT_TOP) ? ` · top ${topOf(cfg, DEFAULT_TOP)} of ${nSeries} series` : '')
    : shown.length < cats.length ? ` · top ${shown.length} of ${cats.length}` : '';

  const option = (th) => {
    const base = baseOption(th);
    if (cfg.type === 'shist') {
      const edges = res.bins || [];
      const labels = edges.slice(0, -1).map((e, i) => `${smart(e)}–${smart(edges[i + 1])}`);
      return { ...base, legend: { ...base.legend, data: serNames }, grid: { left: 8, right: 16, top: 40, bottom: 40, containLabel: true },
        tooltip: { ...base.tooltip, trigger: 'axis' },
        xAxis: { type: 'category', data: labels, name: unit, nameLocation: 'middle', nameGap: 26, ...base._axis },
        yAxis: { type: 'value', name: 'n', ...base._axis },
        series: res.groups.map((g, i) => ({ name: lab(g, d2) || 'all', type: 'bar', stack: 'h', data: g.hist || [], itemStyle: { color: color(th, i) } })) };
    }
    if (cfg.type === 'strend') {
      const top = [...new Set(res.groups.map((g) => lab(g, d2)))].map((s) => [s, res.groups.filter((g) => lab(g, d2) === s).reduce((a, g) => a + g.n, 0)])
        .sort((a, b) => b[1] - a[1]).slice(0, topOf(cfg, DEFAULT_TOP)).map(([s]) => s);
      return { ...base, legend: { ...base.legend, data: top }, grid: { left: 8, right: 16, top: 40, bottom: 30, containLabel: true },
        tooltip: { ...base.tooltip, trigger: 'axis' },
        xAxis: { type: 'category', data: cats, ...base._axis }, yAxis: { type: 'value', name: unit, ...base._axis },
        series: top.map((s, i) => ({ name: s, type: 'line', connectNulls: true, symbolSize: 6, itemStyle: { color: color(th, i) },
          data: cats.map((c) => { const g = pick(c, s); return g ? g[stat] : null; }) })) };
    }
    const yCat = { type: 'category', data: shown, inverse: true, ...base._axis, axisLabel: { ...base._axis.axisLabel, fontFamily: th.sans, color: th.text, width: 220, overflow: 'truncate' } };
    const series = serNames.map((s, i) => (cfg.type === 'sbox'
      ? { name: s, type: 'boxplot', boxWidth: [4, 12], itemStyle: { color: 'transparent', borderColor: color(th, i), borderWidth: 1.5 },
        data: shown.map((c) => { const g = pick(c, s); return g ? [g.min, g.p25, g.median, g.p75, g.max] : []; }) }
      : { name: s, type: 'bar', barMaxWidth: 12, itemStyle: { color: color(th, i) },
        data: shown.map((c) => { const g = pick(c, s); return g ? g[stat] : null; }) }));
    const positive = series.flatMap((s) => s.data.flat()).filter((v) => typeof v === 'number' && v > 0);
    const logMin = positive.length ? 10 ** Math.floor(Math.log10(Math.min(...positive))) : 1;
    return { ...base, legend: { ...base.legend, data: serNames }, grid: { left: 8, right: 20, top: 40, bottom: 40, containLabel: true },
      tooltip: { ...base.tooltip, trigger: 'item' },
      xAxis: { type: cfg.type === 'sbox' ? 'log' : 'value', ...(cfg.type === 'sbox' ? { min: logMin, logBase: 10 } : {}),
        name: `${unit}${cfg.type === 'sbox' ? ' (log)' : ''}`, nameLocation: 'middle', nameGap: 24, ...base._axis },
      yAxis: yCat, series };
  };
  return { title: title + truncated, option, csv, summary, unit };
}

/** A drop-down with check boxes (``single``: radio buttons). The choice is applied when the menu closes,
 *  so several boxes can be ticked in one go (a change re-draws the whole panel). */
export function multiSelect(label, items, selected, onChange, { single = false } = {}) {
  let chosen = new Set(selected);
  const text = () => {
    const names = items.filter((i) => chosen.has(i.value)).map((i) => i.label.replace(/ \([\d,.\s]+\)$/, ''));
    return names.length === 0 ? 'none' : names.length <= 2 ? names.join(', ') : `${names[0]} +${names.length - 1}`;
  };
  const summary = h('summary', { class: 'multi-btn' }, h('span', { class: 'muted' }, `${label} `), h('span', {}, text()));
  const list = h('div', { class: 'multi-list' });
  const draw = (filter = '') => {
    list.replaceChildren(...items.filter((i) => i.label.toLowerCase().includes(filter.toLowerCase())).map((i) =>
      h('label', { class: 'multi-item' },
        h('input', { type: single ? 'radio' : 'checkbox', name: `m-${label}`, checked: chosen.has(i.value),
          onchange: (e) => { if (single) chosen = new Set([i.value]); else if (e.target.checked) chosen.add(i.value); else chosen.delete(i.value); summary.lastChild.textContent = text(); } }),
        ` ${i.label}`)));
  };
  draw();
  const tools = h('div', { class: 'multi-tools' },
    items.length > 8 ? h('input', { class: 'input', type: 'search', placeholder: 'Find…', 'aria-label': `Find in ${label}`, oninput: (e) => draw(e.target.value) }) : null,
    single ? null : h('button', { class: 'btn xs', type: 'button', onclick: () => { chosen = new Set(items.map((i) => i.value)); draw(); summary.lastChild.textContent = text(); } }, 'All'),
    single ? null : h('button', { class: 'btn xs', type: 'button', onclick: () => { chosen = new Set(); draw(); summary.lastChild.textContent = text(); } }, 'None'));
  const box = h('details', { class: 'multi' }, summary, h('div', { class: 'multi-menu' }, tools, list));
  const before = [...chosen].sort().join();
  const close = (e) => { if (box.open && !box.contains(e.target)) box.open = false; };
  document.addEventListener('click', close);
  box.addEventListener('toggle', () => {
    if (box.open) return;
    document.removeEventListener('click', close);
    if ([...chosen].sort().join() !== before) onChange(items.map((i) => i.value).filter((v) => chosen.has(v)));
  });
  return box;
}

/** The units a "dose by size band" panel shows (of its modality): the saved ones that still exist, else the first. */
function sizeDevices(cfg) {
  const list = modDevices(cfg);
  const ok = new Set(list.map((d) => d.id));
  const saved = (cfg.devices || (cfg.device ? [cfg.device] : [])).filter((d) => ok.has(d));
  return saved.length ? saved : list.slice(0, 1).map((d) => d.id);
}

const quoteQ = (v) => `"${String(v).replace(/"/g, '')}"`;

/** "Dose by size band" outside radiography (CT, RF, MG, NM...): the modality's own studies, one exam
 *  region, by the patient's weight or age band; one line per exam, or per unit when several are picked. */
async function buildSizeStats(cfg, q) {
  const mod = cfg.modality || 'CT';
  const metric = METRICS[mod]?.[cfg.metric] ? cfg.metric : Object.keys(METRICS[mod] || METRICS.CT)[0];
  const devs = sizeDevices(cfg);
  if (!devs.length) throw new Error(`No ${MODALITIES[mod] || mod} unit to chart.`);
  const names = devs.map((id) => localDevices.find((d) => d.id === id)?.display_name).filter(Boolean);
  const band = cfg.kind === 'age' ? 'age_band' : 'weight_band';
  const minN = cfg.min_n ?? 3;
  const base = `${query(cfg, q)} device:${names.map(quoteQ).join(',')}`;
  const ask = (qq, series) => stats({ q: qq, metric, by: `${band},${series}`, age_scheme: P.age_scheme, bins: 0, min_n: 1 }).then(toShown);
  const byExam = await ask(base, 'exam');
  // the regions (exams) here, busiest first; the picked ones that exist, else the busiest
  const examN = new Map();
  const examLabel = new Map();
  for (const g of byExam.groups) {
    const k = g.key.exam ?? '—';
    examN.set(k, (examN.get(k) || 0) + g.n);
    examLabel.set(k, g.label.exam ?? k);
  }
  const order = [...examN.keys()].sort((a, b) => examN.get(b) - examN.get(a));
  const multiDev = devs.length > 1;
  let picked = (cfg.anatomies || []).filter((a) => examN.has(a));
  if (cfg.anatomies == null || (cfg.anatomies.length && !picked.length)) picked = order.slice(0, 1);
  if (multiDev) picked = picked.slice(0, 1);
  // several units: one region, a line per unit
  const res = multiDev && picked.length && picked[0] !== '—' ? await ask(`${base} exam:${quoteQ(picked[0])}`, 'device') : byExam;
  const sdim = multiDev ? 'device' : 'exam';
  const bands = res.orders?.[band] || [...new Set(res.groups.map((g) => g.label[band]))];
  // a study with no weight (or age) has no band: not on this axis
  const keep = (g) => g.n >= minN && bands.includes(g.label[band]) && (multiDev || picked.includes(g.key.exam ?? '—'));
  const lines = new Map();
  for (const g of res.groups.filter(keep)) {
    const s = g.label[sdim] ?? g.key[sdim] ?? '—';
    if (!lines.has(s)) lines.set(s, []);
    lines.get(s).push(g);
  }
  const shown = [...lines.keys()];
  const unit = unitLabel(res.unit);
  const kindLabel = cfg.kind === 'age' ? 'age' : 'weight';
  const nCells = res.groups.filter(keep).length;
  const title = `${res.label} (${unit || '1'}) · ${MODALITIES[mod] || mod} · ${names.join(' + ')} · ${picked.length ? picked.map((k) => examLabel.get(k)).join(', ') : 'no region picked'} · by the patient's ${kindLabel} band · ${nCells} bands`;
  const csv = [[sdim, band, 'n', 'n_studies', 'p25', 'median', 'p75']].concat(res.groups.map((g) =>
    [g.label[sdim] ?? g.key[sdim], g.label[band] ?? g.key[band], g.n, g.n_studies, g.p25, g.median, g.p75]));
  const option = (th) => {
    const b = baseOption(th);
    const col = (i) => th.devices[i % th.devices.length];
    const slot = (i) => (i - (shown.length - 1) / 2) * Math.min(0.8 / Math.max(shown.length, 1), 0.12);
    const x = (g, i) => bands.indexOf(g.label[band] ?? g.key[band]) + slot(i);
    const all = shown.flatMap((s) => lines.get(s).map((g) => g.p25)).filter((v) => v > 0);
    const logMin = all.length ? 10 ** Math.floor(Math.log10(Math.min(...all))) : 0.001;
    const med = shown.map((s, i) => ({ name: s, type: 'line', connectNulls: true, symbolSize: 7, z: 3,
      lineStyle: { width: 1.5, color: col(i) }, itemStyle: { color: col(i) },
      data: lines.get(s).filter((g) => g.median > 0).map((g) => ({ value: [x(g, i), g.median], g, s })).sort((p1, p2) => p1.value[0] - p2.value[0]) }));
    const iqr = shown.map((s, i) => ({ name: s, type: 'custom', silent: true, z: 2, tooltip: { show: false }, encode: { x: 0, y: [1, 2] },
      itemStyle: { color: col(i) },
      data: lines.get(s).filter((g) => g.p25 > 0).map((g) => [x(g, i), g.p25, g.p75]),
      renderItem: (params, api) => {
        const a = api.coord([api.value(0), api.value(1)]); const c = api.coord([api.value(0), api.value(2)]);
        return { type: 'group', children: [
          { type: 'line', shape: { x1: a[0], y1: a[1], x2: c[0], y2: c[1] }, style: { stroke: col(i), lineWidth: 2, opacity: 0.55 } },
          { type: 'line', shape: { x1: a[0] - 3, y1: a[1], x2: a[0] + 3, y2: a[1] }, style: { stroke: col(i), lineWidth: 1.5 } },
          { type: 'line', shape: { x1: c[0] - 3, y1: c[1], x2: c[0] + 3, y2: c[1] }, style: { stroke: col(i), lineWidth: 1.5 } }] };
      } }));
    return { ...b, legend: { ...b.legend, data: shown, left: 0, right: 0 },
      grid: { left: 8, right: 20, top: 40, bottom: 52, containLabel: true },
      tooltip: { ...b.tooltip, trigger: 'item', formatter: (p) => {
        const { g, s } = p.data || {};
        if (!g) return '';
        return `${esc(s)} · ${esc(g.label[band] ?? '')}<br>median ${smart(g.median)} ${esc(unit)} · P25–P75 ${smart(g.p25)}–${smart(g.p75)}<br>n ${g.n}`;
      } },
      xAxis: { type: 'value', min: -0.5, max: bands.length - 0.5, interval: 1, name: cfg.kind === 'age' ? "Patient's age band" : "Patient's weight band (kg)",
        nameLocation: 'middle', nameGap: 40, ...b._axis, splitLine: { show: false },
        axisTick: { ...b._axis.axisTick, customValues: bands.map((_, i) => i) },
        axisLabel: { ...b._axis.axisLabel, interval: 0, customValues: bands.map((_, i) => i), formatter: (v) => String(bands[v] ?? '').replace(' kg', '') } },
      yAxis: { type: 'log', min: logMin, logBase: 10, name: `${unit} (log)`, nameLocation: 'middle', nameGap: 44, ...b._axis,
        axisLine: { ...b._axis.axisLine, onZero: false } },
      series: [...iqr, ...med] };
  };
  const mountControls = (opts, update) => {
    const slotEl = opts.querySelector('.anat-slot');
    if (!slotEl) return;
    const items = order.map((k) => ({ value: k, label: `${examLabel.get(k)} (${num(examN.get(k))})` }));
    slotEl.replaceWith(multiSelect('Region', items, picked, (v) => update({ anatomies: v }), { single: multiDev }));
  };
  return { title, option, csv, summary: null, unit, height: '460', mountControls };
}

// One marker and line style per projection (anatomy gives the colour).
const PROJ_STYLE = {
  AP: { symbol: 'circle', dash: 'solid' }, PA: { symbol: 'diamond', dash: [9, 4] }, 'AP/PA': { symbol: 'circle', dash: [9, 4, 2, 4] },
  LAT: { symbol: 'rect', dash: [3, 3] }, OBL: { symbol: 'triangle', dash: [1, 4] }, DV: { symbol: 'pin', dash: [9, 4, 2, 4] },
  DP: { symbol: 'arrow', dash: [2, 2, 6, 2] },
};
const projStyle = (p) => PROJ_STYLE[p] || { symbol: 'roundRect', dash: [5, 5] };

/** "Dose by size band": the protocols of the chosen anatomies on the chosen units, by size band. */
async function buildSize(cfg, q) {
  const devs = sizeDevices(cfg);
  if (!devs.length) throw new Error('No radiography unit to chart.');
  const res = await sizeBands({ device: devs.join(','), kind: cfg.kind || 'weight', other: cfg.other || 'hide', q });
  const f = shownUnit('Gy.cm2');
  const minN = cfg.min_n ?? 3;
  const unit = unitLabel(f[1]);
  const kindLabel = res.kind === 'age' ? 'age' : 'weight';
  const multiDev = res.devices.length > 1;
  const order = res.anatomies.map((a) => a.name);  // busiest first, over the chosen units
  // the picked anatomies that exist here (several units: one anatomy), else the busiest one
  let picked = (cfg.anatomies || []).filter((a) => order.includes(a));
  // never chosen, or none of the chosen exists any more (other units / size type): the busiest; an explicit empty choice stays empty
  if (cfg.anatomies == null || (cfg.anatomies.length && !picked.length)) picked = order.slice(0, 1);
  if (multiDev) picked = picked.slice(0, 1);
  const pickedSet = new Set(picked);
  const devIndex = new Map(res.devices.map((d, i) => [d.id, i]));
  const projections = [...new Set(res.series.filter((s) => pickedSet.has(s.anatomy)).map((s) => s.projection))];
  const label = (s) => (multiDev ? `${s.device} · ${s.projection || 'all views'}` : [s.anatomy, s.projection].filter(Boolean).join(' '));
  const shown = res.series.filter((s) => pickedSet.has(s.anatomy) && s.cells.some((c) => c.n >= minN))
    .sort((a, b) => devIndex.get(a.device_id) - devIndex.get(b.device_id) || a.projection.localeCompare(b.projection));
  const csv = [['device', 'anatomy', 'projection', 'band', 'n', 'p25', 'median', 'p75', 'drl', 'program sets']].concat(res.series.flatMap((s) =>
    s.cells.map((c) => [s.device, s.anatomy, s.projection, res.bands[c.band].label, c.n, c.p25 * f[0], c.median * f[0], c.p75 * f[0], c.drl == null ? '' : c.drl * f[0], s.prefixes.join(' ')])));
  const nCells = shown.reduce((a, s) => a + s.cells.filter((c) => c.n >= minN).length, 0);
  const title = `DAP per exposure (${unit}) · ${res.devices.map((d) => d.name).join(' + ')} · ${picked.length ? picked.join(', ') : 'no anatomy picked'} · by ${kindLabel} band · ${num(res.n_rows)} exposures · ${nCells} bands`
    + (res.n_patient_band ? ` · ${num(res.n_patient_band)} banded from the patient's ${kindLabel} (hollow)` : '')
    + (res.n_hidden ? ` · ${num(res.n_hidden)} in bands outside ICRP 135 / RP 185 hidden` : '')
    + (res.n_other_kind ? ` · ${num(res.n_other_kind)} ${res.kind === 'age' ? 'weight' : 'age'}-type exposures not shown` : '')
    + (res.unparsed.length ? ` · ${res.unparsed.length} names not understood` : '');
  // a reference stated per exposure for the same size band (RP 185 by weight); none by age or per study
  const DRL_NAME = 'DRL per exposure';
  const option = (th) => {
    const base = baseOption(th);
    // colour: the unit when several are compared; else the projection when one anatomy is shown; else the anatomy
    const colorOf = (s) => {
      const i = multiDev ? devIndex.get(s.device_id) : picked.length === 1 ? projections.indexOf(s.projection) : order.indexOf(s.anatomy);
      return th.devices[Math.max(i, 0) % th.devices.length];
    };
    const slot = new Map(shown.map((s, i) => [s, (i - (shown.length - 1) / 2) * Math.min(0.8 / Math.max(shown.length, 1), 0.12)]));
    const nb = res.bands.length;
    const hollow = (c, col) => (c.source === 'name' ? {} : { itemStyle: { color: th.panel, borderColor: col, borderWidth: 2 } });
    const pts = (s) => s.cells.filter((c) => c.n >= minN && c.median > 0).map((c) => ({
      value: [c.band + (slot.get(s) || 0), c.median * f[0]], s, c, ...hollow(c, colorOf(s)) }));
    const all = shown.flatMap((s) => s.cells.filter((c) => c.n >= minN && c.p25 > 0).map((c) => c.p25 * f[0]));
    const logMin = all.length ? 10 ** Math.floor(Math.log10(Math.min(...all))) : 0.001;
    const lines = shown.map((s) => {
      const st = projStyle(s.projection);
      const col = colorOf(s);
      return { name: label(s), type: 'line', connectNulls: true, symbol: st.symbol, symbolSize: 7, data: pts(s),
        lineStyle: { width: 1.5, type: st.dash, color: col }, itemStyle: { color: col }, z: 3 };
    });
    const bars = shown.map((s) => ({
      name: label(s), type: 'custom', silent: true, z: 2, tooltip: { show: false }, encode: { x: 0, y: [1, 2] },
      itemStyle: { color: colorOf(s) },  // the legend takes its colour from the first series of the name
      data: s.cells.filter((c) => c.n >= minN && c.p25 > 0).map((c) => [c.band + (slot.get(s) || 0), c.p25 * f[0], c.p75 * f[0]]),
      renderItem: (params, api) => {
        const a = api.coord([api.value(0), api.value(1)]); const b = api.coord([api.value(0), api.value(2)]);
        const color = colorOf(s);
        return { type: 'group', children: [
          { type: 'line', shape: { x1: a[0], y1: a[1], x2: b[0], y2: b[1] }, style: { stroke: color, lineWidth: 2, opacity: 0.55 } },
          { type: 'line', shape: { x1: a[0] - 3, y1: a[1], x2: a[0] + 3, y2: a[1] }, style: { stroke: color, lineWidth: 1.5 } },
          { type: 'line', shape: { x1: b[0] - 3, y1: b[1], x2: b[0] + 3, y2: b[1] }, style: { stroke: color, lineWidth: 1.5 } }] };
      } }));
    const drl = { name: DRL_NAME, type: 'scatter', symbol: 'rect', symbolSize: [10, 3], itemStyle: { color: th.ref }, z: 4,
      data: shown.flatMap((s) => s.cells.filter((c) => c.n >= minN && c.drl != null)
        .map((c) => ({ value: [c.band + (slot.get(s) || 0), c.drl * f[0]], s, c, drl: true }))) };
    return { ...base, legend: { ...base.legend, data: [...shown.map(label), DRL_NAME], left: 0, right: 0 },
      grid: { left: 8, right: 20, top: 40, bottom: nb > 12 ? 78 : 52, containLabel: true },
      tooltip: { ...base.tooltip, trigger: 'item', formatter: (p) => {
        const { s, c } = p.data || {};
        if (!c) return '';
        return `${esc(s.device)} · ${esc([s.anatomy, s.projection].filter(Boolean).join(' '))} · ${esc(res.bands[c.band].label)}<br>median ${smart(c.median * f[0])} ${esc(unit)} · P25–P75 ${smart(c.p25 * f[0])}–${smart(c.p75 * f[0])}<br>n ${c.n}${c.drl != null ? ` · DRL ${smart(c.drl * f[0])} per exposure (${esc(c.drl_set || '')})` : ''}<br><span style="opacity:.7">${esc(s.prefixes.join(' '))}${c.source === 'name' ? '' : `${s.prefixes.length ? ' · ' : ''}band from the patient's ${kindLabel}${c.source === 'mixed' ? ` (${c.n_patient} of ${c.n})` : ''}`}</span>`;
      } },
      xAxis: { type: 'value', min: -0.5, max: nb - 0.5, interval: 1, name: res.kind === 'age' ? 'Age band in the protocol name' : 'Weight band in the protocol name (kg)', nameLocation: 'middle', nameGap: nb > 12 ? 58 : 40,
        ...base._axis, splitLine: { show: false }, axisTick: { ...base._axis.axisTick, customValues: res.bands.map((_, i) => i) },
        axisLabel: { ...base._axis.axisLabel, interval: 0, rotate: nb > 12 ? 45 : 0, customValues: res.bands.map((_, i) => i),
          formatter: (v) => (res.bands[v] ? res.bands[v].label.replace(' kg', '') : '') } },
      yAxis: { type: 'log', min: logMin, logBase: 10, name: `${unit} (log)`, nameLocation: 'middle', nameGap: 44, ...base._axis,
        axisLine: { ...base._axis.axisLine, onZero: false } },
      series: [...bars, ...lines, drl] };
  };
  // the anatomy picker: its list (with the exposure counts) comes with the data
  const mountControls = (opts, update) => {
    const slotEl = opts.querySelector('.anat-slot');
    if (!slotEl) return;
    const items = res.anatomies.map((a) => ({ value: a.name, label: `${a.name} (${num(a.n)})` }));
    slotEl.replaceWith(multiSelect('Anatomy', items, picked, (v) => update({ anatomies: v }), { single: multiDev }));
  };
  return { title, option, csv, summary: null, unit, height: '460', mountControls };
}

async function buildDrl(cfg, q) {
  const res = await drlCompare({ q: query(cfg, q), set: (DRL_SETS[cfg.set] ? cfg.set : SET), min_n: cfg.drl_min_n ?? 1 });
  for (const r of res.rows) {  // DAP rows in the shown unit; the ratios do not change
    const s = shownUnit(r.unit);
    if (!s) continue;
    if (typeof r.reference === 'number') r.reference *= s[0];
    for (const g of r.groups) scaleKeys(g, STAT_KEYS, s[0]);
    r.unit = unitLabel(s[1]);
  }
  const all = res.rows.filter((r) => r.groups.length && r.groups[0].ratio != null && r.groups[0].n >= (cfg.drl_min_n ?? 1));
  const lim = topOf(cfg, DEFAULT_TOP);  // the highest median / DRL ratios, kept in the server's order
  const keep = all.length > lim ? new Set([...all].sort((a, b) => b.groups[0].ratio - a.groups[0].ratio).slice(0, lim)) : null;
  const rows = keep ? all.filter((r) => keep.has(r)) : all;
  const labels = rows.map((r) => `${r.exam_meaning} · ${r.band_label || 'all'} · ${r.quantity}`);
  const csv = [['exam', 'group', 'quantity', 'n', 'median', 'drl', 'unit', 'median_over_drl', 'status']]
    .concat(all.map((r) => [r.exam, r.band_label, r.quantity, r.groups[0].n, r.groups[0].median, r.reference, r.unit, r.groups[0].ratio, r.groups[0].status]));
  const summary = all.map((r) => ({ label: `${r.exam} · ${r.band_label || 'all'} · ${r.quantity}`, n: r.groups[0].n, median: r.groups[0].median, p75: r.groups[0].p75, mean: r.groups[0].mean, drl: r.reference }));
  const option = (th) => {
    const base = baseOption(th);
    const tone = { below: th.ok, above: th.warn, well_above: th.alert, insufficient: th.muted };
    return { ...base, grid: { left: 8, right: 24, top: 20, bottom: 40, containLabel: true },
      tooltip: { ...base.tooltip, trigger: 'item', formatter: (p) => { const r = rows[p.dataIndex]; const g = r.groups[0];
        return `${esc(labels[p.dataIndex])}<br>median ${smart(g.median)} / DRL ${smart(r.reference)} ${r.unit} = ${num(g.ratio * 100)}% · n ${g.n}${g.status === 'insufficient' ? ' (n small)' : ''}`; } },
      xAxis: { type: 'value', min: 0, max: (v) => Math.max(200, Math.ceil(v.max / 50) * 50), name: '% of DRL (median)', nameLocation: 'middle', nameGap: 24, ...base._axis },
      yAxis: { type: 'category', data: labels, inverse: true, ...base._axis, axisLabel: { ...base._axis.axisLabel, fontFamily: th.sans, color: th.text, width: 260, overflow: 'truncate' } },
      series: [{ type: 'bar', barMaxWidth: 10, data: rows.map((r) => ({ value: r.groups[0].ratio * 100, itemStyle: { color: tone[r.groups[0].status] || th.muted } })),
        markLine: { silent: true, symbol: 'none', data: [{ xAxis: 100 }, { xAxis: 150 }], lineStyle: { color: th.ref, type: 'dashed' }, label: { formatter: (p) => `${p.value}%`, color: th.ref, position: 'end' } } }] };
  };
  return { title: `Median vs ${DRL_SETS[(DRL_SETS[cfg.set] ? cfg.set : SET)]} · ${MODALITIES[cfg.modality || 'CT']} · ${keep ? `top ${rows.length} of ${all.length}` : rows.length} exam groups`, option, csv, summary,
    height: String(Math.max(280, 26 * rows.length + 80)) };
}

export function serverSummary(list, unit) {
  if (!list || !list.length) return null;
  return h('details', { class: 'panel-summary' },
    h('summary', { class: 'muted', style: { cursor: 'pointer', 'font-size': '12px' } }, `Summary table (${list.length} rows)`),
    h('div', { class: 'panel-scroll' }, h('table', { class: 'stats' },
      h('thead', {}, h('tr', {}, h('th', { class: 'l' }, 'Group'), ['n', 'Median', 'P75', 'Mean', ...(list[0].drl !== undefined ? ['DRL'] : [])].map((x) => h('th', {}, x)))),
      h('tbody', {}, list.map((s) => h('tr', {}, h('td', { class: 'l' }, s.label), h('td', {}, num(s.n)), h('td', {}, smart(s.median)),
        h('td', {}, smart(s.p75)), h('td', {}, smart(s.mean)), s.drl !== undefined ? h('td', {}, smart(s.drl)) : null))))),
    unit ? h('p', { class: 'muted small' }, `Unit: ${unit}`) : null);
}
