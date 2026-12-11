// Image grading (reader role): a radiologist grades the diagnostic quality of DX/CR images 1-5,
// ticking the defects seen (imagequality/grading.py). Two ways in:
//   grading.html                      the blind queue: images drawn across the automatic levels,
//                                     shown with their room, exam, projection and size only
//   grading.html?image=ID&study=SID   one image from its study page, with everything in view
// Keys: 1-5 grade, 0 not gradeable, Enter save (and next), S skip, F fit, A 1:1, W reset window.
import '../components/dx-shell.js';
import { h, clear, panel, toast, loading } from '../core/dom.js';
import { gradingNext, gradingScale, gradingPixels, saveGrade, study as getStudy } from '../core/api.js';
import { iqViewer } from '../components/iq-viewer.js';

const page = document.getElementById('page');
const params = new URLSearchParams(location.search);
const single = params.get('image') ? { id: Number(params.get('image')), study: Number(params.get('study')) || null } : null;
const SCALE_HELP = {
  5: 'Excellent: every structure the exam asks for is clearly seen',
  4: 'Good: a minor defect that does not affect the reading',
  3: 'Acceptable: diagnostic, with a defect',
  2: 'Limited: diagnostic for some questions only',
  1: 'Not diagnostic: should be repeated',
  0: 'Not gradeable: a test or phantom shot, the wrong image, not a clinical exposure (left out of the baselines)',
};

const viewer = iqViewer();
const info = h('dl', { class: 'kv small iqg-info' });
const progress = h('p', { class: 'muted small m0' });
const gradeBtns = new Map();
const defectBoxes = new Map();
const saveBtn = h('button', { class: 'btn primary', type: 'button', disabled: true }, single ? 'Save' : 'Save and next');
const skipBtn = h('button', { class: 'btn ghost', type: 'button', title: 'Next image without grading (S)' }, 'Skip');
const gradeList = h('div', { class: 'iqg-grades', role: 'radiogroup', 'aria-label': 'Grade' });
const defectList = h('div', { class: 'iqg-defects' });
const stage = h('div', { class: 'iqg-stage' }, viewer.el);
const touch = matchMedia('(pointer: coarse)').matches;
// touch: one finger pans, or windows while W/L is on (a finger held still, then dragged, windows too)
const wlBtn = h('button', { class: 'btn xs', type: 'button', 'aria-pressed': 'false', title: 'One finger sets the window/level instead of panning' }, 'W/L');
wlBtn.addEventListener('click', () => {
  const on = wlBtn.getAttribute('aria-pressed') !== 'true';
  wlBtn.setAttribute('aria-pressed', String(on));
  viewer.setTouchWindow(on);
});
const tools = h('div', { class: 'iqg-tools' },
  h('button', { class: 'btn xs', type: 'button', title: 'Fit the image (F)', onclick: () => viewer.fit() }, 'Fit'),
  h('button', { class: 'btn xs', type: 'button', title: 'One image pixel per screen pixel (A)', onclick: () => viewer.actual() }, '1:1'),
  h('button', { class: 'btn xs', type: 'button', title: 'The window the console set (W)', onclick: () => viewer.resetWindow() }, 'Reset window'),
  touch ? wlBtn : null,
  h('span', { class: 'muted small' }, touch
    ? 'Pinch: zoom · drag: pan · hold, then drag (or W/L): window/level · double tap: fit'
    : 'Wheel: zoom · drag: pan · right-drag: window/level · double-click: fit'));

let current = null;     // { item, pixels, shownAt }
let upcoming = null;    // Promise of the prefetched next { item, pixels }
let picked = null;      // the grade chosen
let busy = false;
let doneQueue = 0;      // this reader's blind grades (the last answer that said)
const shownIds = new Set();  // shown or skipped this session: not drawn again

function setGrade(g) {
  picked = g;
  for (const [v, b] of gradeBtns) b.setAttribute('aria-checked', String(v === g));
  for (const box of defectBoxes.values()) box.disabled = g === 0;
  saveBtn.disabled = busy || picked == null || !current;
}

function buildControls(grades, defects) {
  clear(gradeList);
  gradeBtns.clear();
  for (const v of [5, 4, 3, 2, 1, 0]) {
    const b = h('button', { class: `btn iqg-grade g${v}${v === 0 ? ' ghost' : ''}`, type: 'button', role: 'radio', 'aria-checked': 'false', title: `${SCALE_HELP[v]} (key ${v})`, onclick: () => setGrade(v) },
      h('span', { class: 'mono' }, String(v)), ' ', grades[v] || '');
    gradeBtns.set(v, b);
    gradeList.append(b);
  }
  clear(defectList);
  defectBoxes.clear();
  for (const [k, label] of Object.entries(defects)) {
    const box = h('input', { type: 'checkbox', value: k });
    defectBoxes.set(k, box);
    defectList.append(h('label', { class: 'small' }, box, ' ', label));
  }
}

function showInfo(item) {
  clear(info);
  const row = (k, v) => (v ? [h('dt', {}, k), h('dd', {}, v)] : null);
  info.append(...[row('Room', item.room), row('Exam', item.exam), row('Protocol', item.protocol),
    row('Anatomy', item.anatomy), row('Projection', [item.projection, item.laterality].filter(Boolean).join(' · ')),
    row('Size', item.size)].flat().filter(Boolean));
}

async function fetchItem() {
  const skip = [...shownIds];
  const r = await gradingNext(skip);
  if (!r.item) return { r, item: null, pixels: null };
  shownIds.add(r.item.id);
  const pixels = await gradingPixels(r.item.id);
  if (!pixels) return fetchItem();  // pruned meanwhile: the next one
  return { r, item: r.item, pixels };
}

function present(next, mine = null) {
  current = next.item ? { ...next, shownAt: performance.now() } : null;
  for (const box of defectBoxes.values()) box.checked = false;
  setGrade(null);
  if (!current) {
    viewer.show(null);
    clear(info);
    info.append(h('p', { class: 'muted small m0' }, 'Nothing left to grade: every cached, scored image has your blind grade. New images arrive as studies are scored (they stay a day in the cache, 14 days once opened here).'));
    skipBtn.disabled = true;
    return;
  }
  skipBtn.disabled = false;
  viewer.show(current.pixels);
  showInfo(current.item);
  if (mine) {
    setGrade(mine.grade);
    for (const d of mine.defects || []) if (defectBoxes.has(d)) defectBoxes.get(d).checked = true;
  }
  if (!single) upcoming = fetchItem().catch(() => null);  // the next one, while this is read
}

function showProgress(done, left) {
  if (done) doneQueue = done.queue;
  progress.textContent = single ? 'Graded with the automatic result in view: kept apart from the blind grades.'
    : `Your blind grades: ${doneQueue}${left != null ? ` · waiting: ${Math.max(0, left - 1)}` : ''}`;
}

async function advance() {
  const next = (await upcoming) || await fetchItem();
  upcoming = null;
  showProgress(null, next.r?.left);  // the prefetched answer's count is older than the last save
  present(next);
}

async function save() {
  if (busy || picked == null || !current) return;
  busy = true;
  saveBtn.disabled = true;
  try {
    const r = await saveGrade(current.item.id, { grade: picked, defects: [...defectBoxes].filter(([, b]) => b.checked).map(([k]) => k),
      source: single ? 'study' : 'queue', seconds: (performance.now() - current.shownAt) / 1000 });
    if (single) {
      toast('Grade saved');
      if (single.study) location.href = `study.html?id=${single.study}#iq-${single.id}`;
    } else {
      showProgress(r.done, null);
      await advance();
    }
  } catch (err) {
    toast(err.message);
  } finally {
    busy = false;
    setGrade(picked);
  }
}

async function skip() {
  if (busy || single || !current) return;
  busy = true;
  try { await advance(); } catch (err) { toast(err.message); } finally { busy = false; setGrade(picked); }
}

saveBtn.addEventListener('click', save);
skipBtn.addEventListener('click', skip);
document.addEventListener('keydown', (ev) => {
  if (ev.target.closest?.('input, textarea, select') && ev.target.type !== 'checkbox') return;
  if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (/^[0-5]$/.test(ev.key)) { setGrade(Number(ev.key)); ev.preventDefault(); }
  else if (ev.key === 'Enter') { save(); ev.preventDefault(); }
  else if (ev.key === 's' || ev.key === 'S') skip();
  else if (ev.key === 'f' || ev.key === 'F') viewer.fit();
  else if (ev.key === 'a' || ev.key === 'A') viewer.actual();
  else if (ev.key === 'w' || ev.key === 'W') viewer.resetWindow();
});

async function start() {
  clear(page);
  page.append(loading('Loading the image…'));
  try {
    let first, mine = null;
    if (single) {
      const meta = await gradingScale();
      buildControls(meta.grades, meta.defects);
      const [pixels, s] = await Promise.all([gradingPixels(single.id), single.study ? getStudy(single.study).catch(() => null) : null]);
      if (!pixels) throw new Error('This image is no longer in the image cache (kept a day, 14 days once opened for grading).');
      const im = s?.image_quality?.images.find((i) => i.id === single.id);
      mine = im?.grades?.mine?.study || null;
      const ev = (s?.events || []).find((e) => e.uid && e.uid === im?.event_uid);
      first = { item: { id: single.id, room: s?.device?.name || null, exam: ev ? `Exposure ${ev.no}` : null,
        protocol: ev?.protocol || null, anatomy: ev?.anatomy || null, projection: ev?.view || null }, pixels };
      shownIds.add(single.id);
    } else {
      first = await fetchItem();
      buildControls(first.r.grades, first.r.defects);
    }
    clear(page);
    const side = panel(single ? 'Your grade' : 'Grade this image', { sub: single ? null : 'Blind: no score, level or exposure index is shown', cls: 'iqg-side' },
      info, gradeList,
      h('h3', { class: 'small m0 iqg-h' }, 'Defects seen'), defectList,
      h('div', { class: 'row jc-end iqg-acts' }, single ? null : skipBtn, saveBtn),
      progress,
      h('p', { class: 'muted small m0' }, 'Grade on a diagnostic monitor in a dim room when you can. The image is the one the console sent, in its own window; adjust it as on the PACS. Each image opened here is recorded in the audit log.'),
      single?.study ? h('a', { class: 'small', href: `study.html?id=${single.study}#iq-${single.id}` }, '← Back to the study') : null);
    page.append(h('div', { class: 'iqg' }, h('div', { class: 'iqg-main' }, tools, stage), side));
    showProgress(first.r?.done, first.r?.left);
    present(first, mine);
  } catch (err) {
    clear(page);
    page.append(h('p', { class: 'error' }, err.message));
  }
}

start();
