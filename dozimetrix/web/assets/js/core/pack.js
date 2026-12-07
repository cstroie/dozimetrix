// The country pack and the population the site examines (GET /api/pack), fetched once per page.
// Pages use it for their defaults and labels: which DRL set is "national" (none in the generic
// pack), the default age groups, whether paediatric-only views apply.

import { packInfo } from './api.js';

const GENERIC = {
  active: { key: 'generic', name_en: 'Generic (EU / ICRP)', drl_system: null, drl_set: null, drl_label: null, age_scheme: null, id_schemes: [] },
  packs: [], population: 'mixed', populations: ['paediatric', 'mixed', 'adult'], children: true, age_scheme: 'ext-head-age',
};

let promise = null;
/** { active: {key, drl_system, drl_set, drl_label, age_scheme, ...}, population, children, age_scheme } */
export function pack() {
  if (!promise) promise = packInfo().catch(() => GENERIC);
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
