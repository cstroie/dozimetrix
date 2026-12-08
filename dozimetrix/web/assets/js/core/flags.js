// Alert flags on a study: one bar per alert category. The colour is the category (dose,
// recurrence, patient, device); the fill is the severity: a filled bar is an alert, an outlined one
// a warning, so the two never depend on colour alone. Colours are the theme's (tokens.css,
// --flag-*) unless an admin set the site's own (Settings → Alert flag colours).

import { h } from './dom.js';

export const CATEGORIES = [
  { key: 'dose', label: 'Dose', hint: 'threshold, × DRL', kinds: ['threshold', 'drl', 'drl_ratio', 'drl_sustained'] },
  { key: 'recurrence', label: 'Recurrence', hint: 'studies per patient, same exam, cumulative dose', kinds: ['count', 'repeat_exam', 'cumulative'] },
  { key: 'patient', label: 'Patient', hint: 'pregnant, protocol band ≠ patient', kinds: ['pregnant', 'protocol_band'] },
  { key: 'device', label: 'Device', hint: 'silent, dose drift, deviation index, protocol drift, QA due', kinds: ['device_silent', 'device_drift', 'device_di', 'protocol_drift', 'qa_due'] },
];
const OF_KIND = Object.fromEntries(CATEGORIES.flatMap((c) => c.kinds.map((k) => [k, c.key])));

export const categoryOf = (kind) => OF_KIND[kind] || 'dose';

/** The site's colours over the theme's: { dose: '#rrggbb', ... }; a missing one keeps the default. */
export function applyFlagColors(colors) {
  const root = document.documentElement.style;
  for (const c of CATEGORIES) {
    if (colors?.[c.key]) root.setProperty(`--flag-${c.key}`, colors[c.key]);
    else root.removeProperty(`--flag-${c.key}`);
  }
}

/** One filled bar per category present, in a fixed order, the category's colour. The alert/warning
 *  level is in the tooltip; an alert also frames the row (studies.js, `hot`). */
export function flagBars(flags) {
  if (!flags?.length) return '';
  const by = new Map();
  for (const f of flags) {
    const k = categoryOf(f.kind);
    (by.get(k) || by.set(k, []).get(k)).push(f);
  }
  return h('span', { class: 'flagbars' }, CATEGORIES.filter((c) => by.has(c.key)).map((c) => {
    const list = by.get(c.key);
    const level = list.some((f) => f.level === 'alert') ? 'alert' : 'warn';
    const text = `${c.label}: ${list.map((f) => `${f.text}${f.level === 'alert' ? ' (alert)' : ' (warning)'}`).join('; ')}`;
    return h('span', { class: `flagbar ${level} cat-${c.key}`, title: text, role: 'img', 'aria-label': text });
  }));
}

/** A sample of the four categories (Settings). */
export function flagLegend() {
  return h('span', { class: 'row', style: { gap: 'var(--sp-3)', 'flex-wrap': 'wrap' } }, CATEGORIES.map((c) =>
    h('span', { class: 'small' }, h('span', { class: 'flagbars' },
      h('span', { class: `flagbar cat-${c.key}` })), ` ${c.label}`)));
}
