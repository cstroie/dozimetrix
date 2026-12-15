// Image quality of a DX/CR study's images (imagequality/ on the server): the level column of the
// exposures table, the panel below it (sub-scores, suggestions, the marked preview) with its
// "Evaluate" button in the panel's header (admin; the server enforces the role).
import { h, toast, panel, loading } from '../core/dom.js';
import { confirmDialog } from '../core/confirm.js';
import { num } from '../core/format.js';
import { t } from '../core/i18n.js';
import { evaluateImageQuality, isSample } from '../core/api.js';

const LEVEL_TAG = { 5: 'ok', 4: 'ok', 3: 'info', 2: 'warn', 1: 'alert' };
const LEGEND = [
  ['field', 'field', 'Exposed (collimated) field found in the image'],
  ['anatomy', 'anatomy', 'Box around the anatomy (the part that is not background)'],
  ['noise', 'noise', 'Flat 64-pixel squares where the noise (grain) was measured'],
  ['edge', 'edges', 'Strongest edges inside the anatomy, where sharpness and overshoot were measured'],
  ['clip', 'clipped', 'Anatomy saturated at the detector or shown pure black/white by the window'],
];
const SUBS = [['exposure', 'Exposure'], ['noise', 'Noise'], ['sharpness', 'Sharpness'],
  ['contrast', 'Contrast'], ['processing', 'Processing (protocol)'], ['framing', 'Framing']];
const SEV_TAG = { 3: 'alert', 2: 'warn', 1: 'info' };
const DI_SRC = { iec: 'DI (IEC 62494-1)', ge_dei: 'DI ≈ 10·log10(GE DEI)' };

const waiting = (iq) => ['pending', 'running'].includes(iq?.request?.status);

/** Attach each image's result to its exposure row (``e._iq``). */
export function attachImageQuality(s, events) {
  const by = new Map((s.image_quality?.images || []).filter((i) => i.event_uid).map((i) => [i.event_uid, i]));
  events.forEach((e) => { e._iq = by.get(e.uid) || null; });
}

/** The exposures table's IQ column. */
export function iqColumn(s) {
  return { key: 'iq', label: 'IQ', sortable: false, render: (e) => iqCell(e, s.image_quality) };
}

function iqCell(e, iq) {
  const r = e._iq;
  if (!r) return waiting(iq) ? h('span', { class: 'muted', title: 'Being evaluated' }, '…') : '';
  if (r.status !== 'done') return h('span', { class: 'muted', title: r.reason || r.status }, r.status);
  if (r.level == null) return h('span', { class: 'muted', title: `Baseline building: ${r.baseline.n} of ${r.baseline.min} comparable images` }, `n ${r.baseline.n}/${r.baseline.min}`);
  return h('a', { href: `#iq-${r.id}`, class: `tag ${LEVEL_TAG[r.level]}`, title: `${r.label} (${num(r.overall, 0)}/100): see Image quality below` }, r.label);
}

/** The panel's "Evaluate" button ("Evaluate again" once scored). */
function evaluateButton(s) {
  if (isSample) return null;
  const iq = s.image_quality;
  const b = h('button', { class: 'btn xs no-print', type: 'button', disabled: waiting(iq),
    title: 'Score the diagnostic image quality of each exposure: from the image cache, else the images are fetched from the PACS' }, iq.images.length ? 'Evaluate again' : 'Evaluate');
  b.addEventListener('click', async () => {
    const cached = (iq?.images || []).some((i) => i.preview);
    if (!cached && !(await confirmDialog('The images of this study are fetched from the PACS (full size), kept one day and scored. This is recorded in the audit log.', { title: 'Evaluate image quality', label: 'Fetch and evaluate' }))) return;
    b.disabled = true;
    try { await evaluateImageQuality(s.id); toast('Evaluation started: the results appear here when done'); } catch (err) { toast(err.message); b.disabled = false; }
  });
  return b;
}

function status(iq) {
  const r = iq.request;
  if (!r) return iq.device_enabled ? 'Scored automatically for this device' : 'Not evaluated (Evaluate fetches the images from the PACS)';
  const at = r.at ? r.at.replace('T', ' ') : '';
  if (r.status === 'pending') return `Queued ${at}`;
  if (r.status === 'running') return `Evaluating since ${at}`;
  if (r.status === 'failed') return `Failed ${at}: ${r.reason || ''}`;
  return `Evaluated ${at}${r.reason ? ` · ${r.reason}` : ''}`;
}

/** The Image quality panel (null for a study that is not DX/CR). */
export function iqPanel(s, events) {
  const iq = s.image_quality;
  if (!iq) return null;
  const no = new Map(events.map((e) => [e.uid, e.no]));
  const body = iq.images.length ? iq.images.map((r) => imageCard(s, r, no.get(r.event_uid), iq))
    : [h('p', { class: 'muted small iq-empty' }, waiting(iq) ? loading('Evaluating…') : 'No image scored yet.')];
  return panel('Image quality', { sub: status(iq), cls: 'iq-panel', actions: evaluateButton(s) }, ...body,
    h('p', { class: 'muted small iq-note' }, 'Relative to the baseline: this device\'s scored images of the same exam, projection and size. Sub-scores 100 = as good as most; exposure is the DI and its band; the level is not a diagnosis (readers\' grades will anchor it). Noise is read at mid-grey of the display; DI by AAPM TG-116.'));
}

function imageCard(s, r, no, iq) {
  const head = h('div', { class: 'iq-head' },
    h('strong', { title: no ? t('iq.card_tip') : null }, no ? `${t('iq.card')} ${no}` : t('iq.card')),
    r.level != null ? h('span', { class: `tag ${LEVEL_TAG[r.level]}` }, r.label) : null,
    r.overall != null ? h('span', { class: 'mono small' }, `${num(r.overall, 0)}/100`) : null,
    r.status !== 'done' ? h('span', { class: 'tag warn', title: r.reason || '' }, r.status) : null,
    r.level == null && r.status === 'done' ? h('span', { class: 'muted small' }, `baseline building: ${r.baseline.n}/${r.baseline.min} comparable images`) : null,
    r.subscores.exposure != null && r.di != null && r.di_action && r.di_confirmed !== false ? null // shown in the Exposure row
      : r.di != null ? h('span', { class: 'mono small', title: DI_SRC[r.di_source] || '' }, `DI ${num(r.di, 1)}${r.di_source === 'ge_dei' ? ' (GE)' : ''}${r.di_action ? ` · ${r.di_action}${r.di_confirmed === false ? ' (not borne out by the noise)' : ''}` : ''}`)
      : (r.ei != null ? h('span', { class: 'mono small', title: 'Exposure index without a target (none configured on the device): compared with this exam\'s usual EI on this room' },
        `EI ${num(r.ei, 0)}${r.ei_rel ? ` · ${num(10 ** (r.ei_rel.db / 10), 1)}× usual (median ${num(r.ei_rel.median, 0)})` : ' · no target'}`) : null));
  const subs = h('div', { class: 'iq-subs' }, SUBS.filter(([k]) => r.subscores[k] != null).map(([k, label]) => {
    const v = r.subscores[k];
    if (k === 'exposure') return exposureRow(r, label);
    return h('div', { class: 'iq-sub' }, h('span', { class: 'small' }, label),
      h('span', { class: 'iq-bar', title: `${label}: ${v}/100` }, h('span', { class: `fill ${v < 30 ? 'alert' : v < 50 ? 'warn' : 'ok'}`, style: { width: `${v}%` } })),
      h('span', { class: 'mono small r' }, String(v)));
  }));
  const sug = r.suggestions.length ? h('ul', { class: 'iq-sug' }, r.suggestions.map((x) => h('li', {},
    h('span', { class: `tag ${SEV_TAG[x.severity] || 'info'}` }, x.severity >= 3 ? 'act' : x.severity === 2 ? 'improve' : 'note'), ' ', x.text)))
    : (r.status === 'done' && r.level != null ? h('p', { class: 'small m0' }, 'Nothing to improve found.') : null);
  const m = r.measures || {};
  const pct = (v) => (v == null ? '—' : `${num(v * 100, 1)} %`);
  const details = h('details', { class: 'iq-details small' }, h('summary', {}, 'Measurements'),
    h('dl', { class: 'kv' },
      h('dt', {}, 'Noise (mid-grey)'), h('dd', { class: 'mono' }, m.noise == null ? '—' : `${num(m.noise * 100, 2)} % of the display range`),
      m.chest ? [h('dt', {}, t('iq.noise_lung')), h('dd', { class: 'mono' }, m.noise_lung == null ? '—' : `${num(m.noise_lung * 100, 2)} %`)] : null,
      h('dt', {}, 'Edge width 10–90 %'), h('dd', { class: 'mono' }, m.edge_mm == null ? (m.edge_note === 'processing' ? t('iq.edge_processing') : '—') : `${num(m.edge_mm, 2)} mm (p90 ${num(m.edge_p90_mm, 2)}; direction ratio ${num(m.edge_anisotropy, 2)})`),
      h('dt', {}, 'Edge overshoot'), h('dd', { class: 'mono' }, pct(m.halo)),
      h('dt', {}, m.chest ? t('iq.cnr_chest') : 'Bone/soft-tissue CNR'), h('dd', { class: 'mono' }, m.cnr == null ? '—' : num(m.cnr, 1)),
      h('dt', {}, 'Display range used'), h('dd', { class: 'mono' }, pct(m.range_used)),
      h('dt', {}, 'Clipped'), h('dd', { class: 'mono' }, `detector ${pct(m.clip_raw)} · black ${pct(m.clip_black)} · white ${pct(m.clip_white)}`),
      h('dt', {}, 'Empty field'), h('dd', { class: 'mono' }, pct(m.unused_frac)),
      m.chest ? [h('dt', {}, t('iq.below_lungs')), h('dd', { class: 'mono' }, m.below_lungs_mm == null ? t('iq.not_found') : `${num(m.below_lungs_mm / 10, 1)} cm`)] : null,
      h('dt', {}, 'Field'), h('dd', { class: 'mono' }, m.field_mm ? `${num(m.field_mm[0] / 10, 1)} × ${num(m.field_mm[1] / 10, 1)} cm` : '—'),
      h('dt', {}, 'Baseline'), h('dd', { class: 'mono' }, `${r.baseline.key || '—'} (n ${r.baseline.n ?? 0})`),
      r.size_class ? [h('dt', {}, 'Console size class'), h('dd', { class: 'mono' }, r.size_class)] : null));
  const img = r.preview ? h('a', { href: `/api/studies/${s.id}/image-quality/${r.id}/preview.png`, target: '_blank', rel: 'noopener', class: 'iq-preview', title: 'Open the preview (green: field, cyan: anatomy, yellow: noise tiles, magenta: edges, red: clipped)' },
    h('img', { src: `/api/studies/${s.id}/image-quality/${r.id}/preview.png`, alt: `Preview of exposure ${no || ''} with the measured regions marked`, loading: 'lazy' }),
    h('span', { class: 'iq-legend' }, LEGEND.map(([c, t, tip]) => h('span', { title: tip }, h('i', { class: c }), t))))
    : (iq.preview_hidden ? null : h('div', { class: 'iq-preview none muted small' }, 'Image no longer cached'));
  return h('div', { class: 'iq-image', id: `iq-${r.id}` }, img, h('div', { class: 'iq-text' }, head, subs, sug, gradeLine(s, r, iq), details));
}

const BAND_TAG = { target: 'ok', over: 'warn', under: 'warn', excessive: 'alert', repeat: 'alert' };

/** Exposure in its own terms, not as points: the DI and its AAPM TG-116 band; without a trusted
 *  DI, the noise against what the mAs predicts; and burned-out anatomy. */
function exposureRow(r, label) {
  const parts = [];
  let tag = null;
  if (r.di != null && r.di_action && r.di_confirmed !== false) {
    parts.push(`DI ${r.di > 0 ? '+' : ''}${num(r.di, 1)}`);
    tag = [BAND_TAG[r.di_action], t(`iq.band_${r.di_action}`)];
  } else if (r.noise_z != null) {
    parts.push(`${t('iq.noise_vs_mas')} ${r.noise_z > 0 ? '+' : ''}${num(r.noise_z, 1)} SD`);
    tag = r.noise_z > 1 ? ['warn', t('iq.noisier')] : ['ok', t('iq.as_expected')];
  }
  const clip = r.measures?.clip_raw;
  if (clip > 0.002) {
    parts.push(`${t('iq.burned_out')} ${num(clip * 100, 1)} %`);
    if (!tag || tag[0] === 'ok') tag = ['warn', t('iq.burned_out')];
  }
  return h('div', { class: 'iq-sub iq-exp', title: t('iq.exposure_tip') }, h('span', { class: 'small' }, label),
    h('span', { class: 'mono small' }, parts.join(' · ')),
    tag ? h('span', { class: `tag ${tag[0]} r` }, tag[1]) : h('span', {}));
}

const GRADE_WORD = { 5: 'Excellent', 4: 'Good', 3: 'Acceptable', 2: 'Limited', 1: 'Not diagnostic', 0: 'Not gradeable' };

/** Readers' grades of the image (blind and on the study page apart) and, for a reader, theirs
 *  with a link to grade it in the full-resolution viewer. */
function gradeLine(s, r, iq) {
  const g = r.grades;
  const parts = [];
  if (g?.queue?.n) parts.push(`blind ${num(g.queue.mean, 1)} (n ${g.queue.n})`);
  if (g?.study?.n) parts.push(`on the study page ${num(g.study.mean, 1)} (n ${g.study.n})`);
  if (g?.not_gradeable) parts.push(`not gradeable ×${g.not_gradeable}`);
  const mine = g?.mine?.study || g?.mine?.queue;
  const canGrade = iq.can_grade && !isSample && r.status === 'done';
  if (!parts.length && !canGrade) return null;
  return h('div', { class: 'iq-grade small' },
    h('span', { class: 'muted' }, 'Readers:'), h('span', {}, parts.length ? parts.join(' · ') : 'not graded yet'),
    mine ? h('span', { class: `tag ${mine.grade >= 4 ? 'ok' : mine.grade === 3 ? 'info' : mine.grade === 0 ? '' : mine.grade === 2 ? 'warn' : 'alert'}`,
      title: `Your grade${g.mine.study ? '' : ' (blind)'}${mine.defects?.length ? `; defects: ${mine.defects.join(', ')}` : ''}` }, `You: ${mine.grade} ${GRADE_WORD[mine.grade]}`) : null,
    canGrade && r.image ? h('a', { class: 'btn xs no-print', href: `grading.html?image=${r.id}&study=${s.id}`, title: 'Open the image at full resolution and grade it 1-5 (the opening is recorded in the audit log)' }, mine ? 'Change your grade' : 'Grade')
      : (canGrade ? h('span', { class: 'muted' }, '(image no longer cached: Evaluate again to grade it)') : null));
}
