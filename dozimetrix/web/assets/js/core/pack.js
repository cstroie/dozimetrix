// The country pack and the population the site examines (GET /api/pack), fetched once per page.
// Pages use it for their defaults and labels: which DRL set is "national" (none in the generic
// pack), the default age groups, whether paediatric-only views apply.

import { packInfo, isSample } from './api.js';

const GENERIC = {
  active: { key: 'generic', name_en: 'Generic (EU / ICRP)', language: 'en', nomenclator: {}, drl_system: null, drl_set: null, drl_label: null, age_scheme: null, id_schemes: [] },
  packs: [], population: 'mixed', populations: ['paediatric', 'mixed', 'adult'], children: true, age_scheme: 'ext-head-age',
};

// the bundled sample data is a Romanian children's hospital's
const SAMPLE = {
  ...GENERIC,
  active: { key: 'ro', name_en: 'Romania', language: 'ro', drl_system: 'ro-drl-ms838-2025', drl_set: 'ro-ms838-2025', drl_label: 'OMS 838/2025', age_scheme: 'ro-drl-age', id_schemes: ['ro_cnp'],
    nomenclator: { xa: 'ro-insp-1255-xa', mg: 'ro-insp-1255-rx', nm: 'ro-insp-1255-nm', nmh: 'ro-insp-1255-nm-hybrid' } },
  age_scheme: 'ro-drl-age',
};

let promise = null;
/** { active: {key, drl_system, drl_set, drl_label, age_scheme, ...}, population, children, age_scheme } */
export function pack() {
  if (!promise) promise = isSample ? Promise.resolve(SAMPLE) : packInfo().catch(() => GENERIC);
  return promise;
}

/** The DRL set compared with by default: the national one, else European RP 185. */
export const defaultSet = (p) => p.active.drl_set || 'ec-rp185-2018';

/** {set key: label} of the DRL sets this site can compare with. */
export function drlSets(p) {
  const out = {};
  if (p.active.drl_set) out[p.active.drl_set] = `National ${p.active.drl_label || p.active.drl_set}`;
  out['ec-rp185-2018'] = 'European RP 185';
  return out;
}
