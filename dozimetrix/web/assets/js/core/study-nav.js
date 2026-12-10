// Previous / next study from the list the user came from: Studies or Alerts.
//
// Each list page records how to fetch it again and the study ids of the page it shows (per
// tab, in sessionStorage; the last list shown wins). A study page finds itself in that list
// and steps to its neighbours, fetching the adjacent page of the same list at an edge.
// Alerts can name one study more than once, so the position is kept along with the id.

import { h } from './dom.js';
import { studies, alertList } from './api.js';

const KEY = 'studies.nav';

function save(nav) {
  try { sessionStorage.setItem(KEY, JSON.stringify(nav)); } catch { /* storage full or off: no navigation, nothing breaks */ }
}

function read() {
  try { return JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch { return null; }
}

/** Studies page: remember the list as it is now shown. */
export function rememberList(state, q, rows, total) {
  save({
    src: 'studies', q, sort: state.sort, dir: state.dir, page: state.page || 1, size: state.size || 50, total,
    ids: rows.map((r) => r.id).filter((id) => id != null),
  });
}

/** Alerts page: remember its filters, the page shown (offset / size) and the alerts' studies. */
export function rememberAlerts(params, offset, size, rows, total) {
  save({ src: 'alerts', params, page: Math.floor(offset / size) + 1, size, total, ids: rows.map((r) => r.study_id ?? null) });
}

/** A list row was opened: its position, so a study named twice steps from the right one. */
export function markCurrent(index) {
  const nav = read();
  if (nav) save({ ...nav, cur: index });
}

const NOUN = { studies: 'study', alerts: 'alert' };

async function loadPage(nav, page) {
  let ids;
  let total = nav.total;
  if (nav.src === 'alerts') {
    const rows = await alertList({ ...nav.params, limit: nav.size, offset: (page - 1) * nav.size });
    ids = (rows || []).map((r) => r.study_id ?? null);
  } else {
    const res = await studies({ q: nav.q, sort: nav.sort, dir: nav.dir, page, size: nav.size });
    ids = (res.rows || []).map((r) => r.id).filter((id) => id != null);
    total = res.total ?? total;
  }
  const next = { ...nav, page, total, ids, cur: undefined };
  save(next);
  return next;
}

function indexOf(nav, id) {
  return nav.cur != null && nav.ids[nav.cur] === id ? nav.cur : nav.ids.indexOf(id);
}

/** The position before (-1) or after (+1) the current one that names a study: [nav, index] or null. */
async function neighbour(id, step) {
  let nav = read();
  if (!nav) return null;
  let i = indexOf(nav, id);
  if (i < 0) return null;
  for (;;) {
    i += step;
    if (i < 0) {
      if (nav.page <= 1) return null;
      nav = await loadPage(nav, nav.page - 1);
      i = nav.ids.length;
      continue;
    }
    if (i >= nav.ids.length) {
      if (nav.page * nav.size >= (nav.total ?? 0) || !nav.ids.length) return null;
      nav = await loadPage(nav, nav.page + 1);
      i = -1;
      continue;
    }
    if (nav.ids[i] != null) return [nav, i];  // an alert without a study is stepped over
  }
}

/** The ‹ › split button for a study page (hidden when the study was not opened from a list). */
export function studyNav(id) {
  const nav = read();
  const i = nav ? indexOf(nav, id) : -1;
  if (i < 0) return null;
  const noun = NOUN[nav.src] || 'study';
  const pos = (nav.page - 1) * nav.size + i + 1;
  const total = nav.total ?? nav.ids.length;
  const go = (step) => async (e) => {
    const btn = e.currentTarget;  // gone after the await
    btn.disabled = true;
    try {
      const found = await neighbour(id, step);
      if (found) {
        const [n, j] = found;
        save({ ...n, cur: j });
        location.href = `study.html?id=${n.ids[j]}`;
      }
    } finally { btn.disabled = false; }
  };
  return h('span', { class: 'seg nav-split no-print', role: 'group', 'aria-label': `${noun[0].toUpperCase()}${noun.slice(1)} ${pos} of ${total} in the list` },
    h('button', { type: 'button', title: `Previous ${noun} (${pos} of ${total})`, 'aria-label': `Previous ${noun}`, disabled: pos <= 1, onclick: go(-1) }, '‹'),
    h('button', { type: 'button', title: `Next ${noun} (${pos} of ${total})`, 'aria-label': `Next ${noun}`, disabled: pos >= total, onclick: go(1) }, '›'));
}
