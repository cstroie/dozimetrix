// Exam mapping helpers shared by Protocol mappings and Mapping audit: the families, the code
// list each maps to (radiography and fluoroscopy share one nomenclator: each gets its half), and
// the grouped code picker.
import { h } from '../core/dom.js';
import { codes } from '../core/api.js';
import { pack } from '../core/pack.js';

const ALL_FAMILIES = { rx: 'Radiography', rf: 'Fluoroscopy', xa: 'Interventional (XA)', ct: 'CT', mg: 'Mammography', nm: 'Nuclear medicine', nmh: 'PET/CT, SPECT/CT' };
// the core nomenclator, and the families the country pack codes (Romania: the OMS 1255 codes)
export const SYSTEM = { rx: 'ro-nom-rx', rf: 'ro-nom-rx', ct: 'ro-nom-ct', ...((await pack()).active.nomenclator || {}) };
/** The families this installation classifies (those with a code list). */
export const FAMILIES = Object.fromEntries(Object.entries(ALL_FAMILIES).filter(([k]) => SYSTEM[k]));
export const FIELD_LABEL = { protocol: 'Protocol', anatomy: 'Anatomy', study_description: 'Study description', procedure_name: 'Procedure' };
const codeCache = new Map();

export async function codeList(fam) {
  const sys = SYSTEM[fam];
  if (!codeCache.has(sys)) codeCache.set(sys, await codes(sys));
  const all = codeCache.get(sys);
  // radiography and fluoroscopy share one nomenclator: offer the relevant half
  if (fam === 'rx') return all.filter((c) => c.code.startsWith('RG-'));
  if (fam === 'rf') return all.filter((c) => c.code.startsWith('RF-'));
  if (fam === 'mg') return all.filter((c) => c.code.startsWith('SM'));
  return all;
}

export function codeSelect(list) {
  const groups = new Map();
  for (const c of list) {
    if (!groups.has(c.chapter)) groups.set(c.chapter, []);
    groups.get(c.chapter).push(c);
  }
  return h('select', { class: 'input', 'aria-label': 'Exam code' },
    h('option', { value: '' }, '— choose exam —'),
    [...groups].map(([chapter, cs]) => h('optgroup', { label: chapter || '' },
      cs.map((c) => h('option', { value: c.code }, `${c.code} · ${c.meaning}`)))));
}
