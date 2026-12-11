// Overview: studies per modality, alert queue, work to act on, doses vs DRL, rooms this week,
// device feed health, services, exam lookup. The slower panels (/api/overview/more) fill in after.

import '../components/dx-shell.js';
import { h, append, loading, clear, toast, panelHead, pageHead } from '../core/dom.js';
import { t } from '../core/i18n.js';
import { num, ago, dateTime } from '../core/format.js';
import { live } from '../core/live.js';
import { overview, overviewMore, lookup, studyHref, studyLabel, ackAlert, deadlineDone, isSample, dropCache } from '../core/api.js';

// the API's groups are CT, DX, RF, XA, MG, NM, PT; anything else takes the accent
const MOD_COLOR = { CT: '--m-ct', DX: '--m-dx', CR: '--m-dx', RF: '--m-rf', XA: '--m-xa', MG: '--m-mg', NM: '--m-nm', PT: '--m-pt' };
const modColor = (code) => MOD_COLOR[code] || '--accent';
const page = document.getElementById('page');

function sparkline(values, colorVar) {
  const w = 120;
  const hgt = 44;
  const min = Math.min(...values) * 0.9;
  const max = Math.max(...values);
  const bw = w / values.length;
  return h('svg', { width: w, height: hgt, viewBox: `0 0 ${w} ${hgt}`, 'aria-hidden': 'true' },
    values.map((v, i) => h('rect', { x: (i * bw + 1).toFixed(1), width: (bw - 2).toFixed(1),
      y: (hgt - ((v - min) / (max - min || 1)) * hgt).toFixed(1), height: (((v - min) / (max - min || 1)) * hgt).toFixed(1),
      fill: `var(${colorVar})`, opacity: i === values.length - 1 ? 1 : 0.55 })));
}

function kpis(mods) {
  return h('section', { class: 'kpis', 'aria-label': 'Studies per modality' },
    mods.map((m) => h('a', { class: 'kpi', href: `studies.html?mod=${encodeURIComponent(m.code)}&q=${encodeURIComponent('date:90d origin:local -phantom')}`, title: `${m.label}: ${m.weekly.join(', ')}` },
      h('span', { class: 'code', style: { color: `var(${modColor(m.code)})` } }, m.label),
      h('span', { class: 'v' }, num(m.week)),
      h('span', { class: 'm' }, `${t('overview.thisweek')} · ${m.delta_pct > 0 ? '+' : ''}${m.delta_pct}%`),
      h('span', { class: 'm mono' }, `${num(m.month)} ${t('overview.thismonth')}`),
      sparkline(m.weekly, modColor(m.code)))));
}

/** Alerts from the API carry study_id (their own id is the alert's); sample alerts do not. */
function alertHref(a) {
  return studyHref(a.study_id != null ? { id: a.study_id } : { accession: a.accession });
}

const QUEUE_MAX = 5;  // the overview shows the most recent open alerts; the full list is on alerts.html

function alertQueue(allAlerts, now, total) {
  const alerts = allAlerts.slice(0, QUEUE_MAX);
  const list = h('ul', { class: 'queue' });
  for (const a of alerts) {
    const li = h('li', {},
      h('span', { class: `tag ${a.level}` }, a.kind),
      h('span', {}, h('a', { class: 't', href: alertHref(a) }, a.title), h('br'),
        h('span', { class: 'm mono' }, `${a.accession || (a.study_id != null ? `study ${a.study_id}` : '—')} · ${dateTime(a.time)} · ${ago(a.time, now)} ago`)),
      h('span', { class: 'v' }, a.value, h('br'), h('span', { class: 'm' }, a.limit)),
      h('span'),
      h('span', { class: 'acts' },
        h('a', { class: 'btn', href: alertHref(a) }, t('overview.open')),
        h('button', { class: 'btn', type: 'button', onclick: async (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          if (isSample) {
            li.classList.add('acked');
            toast(`Acknowledged: ${a.title} (sample mode, not saved)`);
            return;
          }
          try {
            await ackAlert(a.id, null);
            li.classList.add('acked');
            toast(`Acknowledged: ${a.title}`);
          } catch (err) {
            btn.disabled = false;
            toast(err.message);
          }
        } }, t('overview.ack'))));
    list.append(li);
  }
  const open = total ?? allAlerts.length;  // the API lists the newest few and sends the total
  return h('section', { class: 'panel', id: 'alerts', 'aria-labelledby': 'h-q' },
    panelHead(t('overview.alerts'), { id: 'h-q' }, h('span', { class: 'tag alert' }, `${open} open`),
      open > alerts.length ? h('a', { class: 'btn xs ghost', href: 'alerts.html' }, t('overview.allalerts').replace('{n}', open)) : null),
    list);
}

function feedHealth(feeds, now) {
  const today = (now || '').slice(0, 10);
  const days = feeds[0]?.days.map((d) => {
    const wd = new Date(`${d.date}T12:00`).toLocaleDateString(document.documentElement.lang, { weekday: 'short' }).slice(0, 2);
    return d.date === today ? `${wd} ${d.date.slice(8)}*` : `${wd} ${d.date.slice(8)}`;
  }) || [];
  const stale = feeds.filter((f) => f.status !== 'ok').length;
  const grid = h('div', { class: 'feed', role: 'table', 'aria-label': 'Studies received per device, last 7 days' },
    h('span', { class: 'hd', role: 'columnheader', style: { 'text-align': 'left' } }, t('overview.device')),
    days.map((d) => h('span', { class: 'hd', role: 'columnheader' }, d)),
    h('span', { class: 'hd r', role: 'columnheader' }, t('overview.last')));
  for (const f of feeds) {
    const max = Math.max(1, ...f.days.map((d) => d.n));
    append(grid, [h('span', { role: 'rowheader' }, f.name),
      f.days.map((d) => h('i', { class: `c ${d.n ? '' : 'zero'}`, role: 'cell', title: `${d.date}: ${d.n} studies${d.date === today ? ' so far today' : ''}`,
        style: { opacity: d.n ? (0.45 + (d.n / max) * 0.55).toFixed(2) : '1' } })),
      h('span', { class: 'last', role: 'cell', style: { color: f.status === 'ok' ? 'var(--text)' : 'var(--muted)' }, title: f.status === 'ok' ? undefined : t('overview.stale') },
        !f.last_study ? '—' : f.status === 'ok' ? dateTime(f.last_study).slice(11) : ago(f.last_study, now))]);
  }
  return h('section', { class: 'panel', 'aria-labelledby': 'h-f' },
    panelHead(t('overview.feeds'), { id: 'h-f' }, stale ? h('span', { class: 'tag warn' }, `${stale} ${t('overview.stale')}`) : null),
    grid, h('p', { class: 'muted', style: { 'font-size': '11px', padding: '0 12px 10px' } }, `${t('overview.feed.hint')} * today, still filling.`));
}

/* ---------- the slower panels: drawn as placeholders, filled from /api/overview/more ---------- */

const fmtX = (x) => `${x.toFixed(2)}×`;
const sub = (key, vars) => Object.entries(vars).reduce((s, [k, v]) => s.replace(`{${k}}`, v), t(key));

function drlPanel(drl, labels) {
  const body = !drl.groups.length
    ? [h('p', { class: 'muted small', style: { padding: '10px 12px' } }, sub('overview.drl.none', { n: drl.min_n ?? 10 }))]
    : drl.groups.map((g) => [
      h('div', { class: 'drl-mod' },
        h('span', { class: 'code', style: { color: `var(${modColor(g.group)})` } }, labels[g.group] || g.group),
        h('span', { class: 'muted small' }, sub('overview.drl.judged', { n: g.judged })),
        h('span', { class: `tag ${g.above ? 'warn' : 'ok'}` }, sub('overview.drl.above', { n: g.above })),
        g.well_above ? h('span', { class: 'tag alert' }, sub('overview.drl.well', { n: g.well_above })) : null),
      h('ul', { class: 'drl-top' }, g.top.map((x) => h('li', {},
        h('span', { class: 't', title: `${x.meaning} · ${x.band || ''} · ${x.quantity} · n ${x.n}` }, `${x.meaning}${x.band ? ` · ${x.band}` : ''}`),
        h('span', { class: 'muted small mono' }, `n ${num(x.n)}`),
        h('span', { class: `v ${x.status === 'well_above' ? 'alert' : x.status === 'above' ? 'warn' : ''}`,
          style: { color: x.status === 'well_above' ? 'var(--alert)' : x.status === 'above' ? 'var(--warn)' : 'var(--text)' } }, fmtX(x.ratio)))))]);
  return h('section', { class: 'panel', 'aria-labelledby': 'h-drl' },
    panelHead(sub('overview.drl', { n: drl.days ?? 90 }), { id: 'h-drl' }, h('a', { class: 'btn xs ghost', href: 'drl.html' }, `${t('overview.open')} →`)),
    body, h('p', { class: 'muted', style: { 'font-size': '11px', padding: '0 12px 10px' } }, sub('overview.drl.hint', { n: drl.min_n ?? 10, set: drl.name || drl.set || 'DRL' })));
}

function roomsPanel(rooms) {
  const rows = rooms.map((r) => h('tr', {},
    h('td', {}, h('span', { style: { color: `var(${modColor(r.modality)})` } }, '■ '), r.name),
    h('td', { class: 'num mono' }, num(r.week), h('span', { class: 'muted small' }, ` / ${num(r.usual_week)}`)),
    h('td', { class: 'num mono' }, r.dose_vs_usual == null ? h('span', { class: 'muted' }, '—')
      : r.flag ? h('span', { class: 'tag warn' }, fmtX(r.dose_vs_usual)) : fmtX(r.dose_vs_usual))));
  return h('section', { class: 'panel', 'aria-labelledby': 'h-rooms' },
    panelHead(t('overview.rooms'), { id: 'h-rooms' }, rooms.some((r) => r.flag) ? h('span', { class: 'tag warn' }, String(rooms.filter((r) => r.flag).length)) : null),
    h('table', { class: 'grid svc-table' },
      h('thead', {}, h('tr', {}, h('th', {}, t('overview.device')),
        h('th', { class: 'num' }, `${t('overview.rooms.studies')} / ${t('overview.rooms.usual')}`), h('th', { class: 'num' }, t('overview.rooms.dose')))),
      h('tbody', {}, rows)),
    h('p', { class: 'muted', style: { 'font-size': '11px', padding: '6px 12px 10px' } }, t('overview.rooms.hint')));
}

function todoPanel(todo) {
  const items = [
    [todo.followups_open, 'overview.todo.inform', 'followups.html', 'warn'],
    [todo.followups_informed, 'overview.todo.skin', 'followups.html', ''],
    [todo.followups_overdue, 'overview.todo.overdue', 'followups.html', 'alert'],
    [todo.incidents_unassessed, 'overview.todo.unassessed', 'incidents.html', 'warn'],
    [todo.incidents_open, 'overview.todo.incidents', 'incidents.html', ''],
  ].filter(([n]) => n > 0);
  const total = (todo.followups_open || 0) + (todo.followups_informed || 0) + (todo.incidents_open || 0);
  return h('section', { class: 'panel', 'aria-labelledby': 'h-todo' },
    panelHead(t('overview.todo'), { id: 'h-todo' }, total ? h('span', { class: 'tag warn' }, String(total)) : null),
    items.length ? h('ul', { class: 'todo' }, items.map(([n, key, href, level]) => h('li', {},
      h('span', { class: `tag ${level}` }, num(n)), h('a', { href }, t(key)))))
      : h('p', { class: 'muted small', style: { padding: '10px 12px' } }, t('overview.todo.none')));
}

const slot = (title) => h('section', { class: 'panel' }, panelHead(title), loading(t('state.loading')));

async function fillMore(slots, labels) {
  try {
    const more = await overviewMore();
    slots.drl.replaceWith(drlPanel(more.drl, labels));
    slots.rooms.replaceWith(more.rooms?.length ? roomsPanel(more.rooms) : h('span', { hidden: true }));
    slots.todo.replaceWith(more.todo ? todoPanel(more.todo) : h('span', { hidden: true }));
  } catch (err) {
    for (const el of Object.values(slots)) el.replaceWith(h('section', { class: 'panel' }, h('p', { class: 'muted small', style: { padding: '10px 12px' } }, err.message)));
  }
}

// background services (live): redrawn in place by the `services` topic
const servicesBody = h('div', { class: 'services' }, loading(t('state.loading')));
const SVC_TAG = { ok: ['ok', 'running'], warn: ['warn', 'check'], alert: ['alert', 'down'], idle: ['', 'idle'] };

function sinceText(at) {
  if (!at) return '';
  const s = Math.max(0, Math.round((Date.now() - new Date(at).getTime()) / 1000));
  return s < 90 ? `${s} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
}

let lastServices = null;
function drawServices(list) {
  lastServices = list;
  // two columns: the service with its detail under it (wraps), then state and age stacked
  servicesBody.replaceChildren(h('table', { class: 'grid svc-table' }, h('tbody', {}, list.map((x) => {
    const [cls, label] = SVC_TAG[x.state] || ['', x.state];
    return h('tr', {},
      h('td', {}, x.name, x.detail ? h('div', { class: 'muted small', style: { 'overflow-wrap': 'anywhere' } }, x.detail) : null),
      h('td', { style: { 'text-align': 'right', 'white-space': 'nowrap', width: '1%' } },
        h('span', { class: `tag ${cls}` }, label),
        x.at ? h('div', { class: 'muted small mono', title: `last heartbeat ${x.at.replace('T', ' ')}` }, sinceText(x.at)) : null));
  }))));
}
setInterval(() => lastServices && drawServices(lastServices), 15000);  // tick the ages

function servicesPanel() {
  return h('section', { class: 'panel', 'aria-labelledby': 'h-svc' },
    panelHead(t('overview.services'), { id: 'h-svc' },
      h('a', { class: 'muted small', href: 'integration.html' }, 'Integration →')),
    servicesBody);
}

function lookupPanel() {
  const results = h('div', { class: 'lookup-results', style: { display: 'flex', 'flex-direction': 'column', gap: '6px' }, 'aria-live': 'polite' });
  let seq = 0;
  const input = h('input', { id: 'lk', class: 'input mono', type: 'search', autocomplete: 'off', placeholder: 'A2026…',
    oninput: async () => {
      const mine = ++seq;
      const found = await lookup(input.value);
      if (mine !== seq) return;
      clear(results);
      for (const s of found) {
        results.append(h('a', { class: 'res', href: s.id != null || s.modality === 'XA' ? studyHref(s) : `studies.html?q=${encodeURIComponent('acc:' + s.accession)}` },
          h('span', { class: 'tag info' }, s.modality), h('span', { class: 'mono' }, studyLabel(s)), h('span', { class: 'mono' }, s.dose),
          h('span', { class: 'd' }, `${s.description} · ${s.device_name} · ${dateTime(s.date)}`)));
      }
      if (input.value.trim().length >= 3 && !found.length) results.append(h('span', { class: 'muted' }, t('state.empty')));
    } });
  return h('section', { class: 'panel lookup-panel', 'aria-labelledby': 'h-l' },
    panelHead(t('overview.lookup'), { id: 'h-l' }),
    h('div', { class: 'lookup' }, h('label', { class: 'muted small', for: 'lk' }, t('overview.lookup.label')), input, results,
      h('span', { class: 'muted small' }, t('overview.lookup.hint'))));
}

// Reporting deadlines of Order 1255/2016 (art. 8 quarterly, art. 12 annual): shown as the date
// approaches; a person marks one as sent, Dozimetrix sends nothing.
function deadlinePanel(list, reload) {
  if (!list?.length) return null;
  const rows = list.map((d) => {
    const period = d.set ? '' : d.quarter ? `T${d.quarter} ${d.year}` : String(d.month || d.year);
    const left = d.days_left < 0 ? t('deadline.late').replace('{n}', -d.days_left) : t('deadline.left').replace('{n}', d.days_left);
    const href = d.set ? 'local-drl.html' : `reports.html?r=${encodeURIComponent(d.spec)}`;
    const lang = document.documentElement.lang === 'ro' ? 'ro' : 'en';
    return h('li', {},
      h('span', { class: `tag ${d.level}` }, d.level === 'alert' ? '!' : '·'),
      h('span', {}, h('span', { class: 't' }, period ? `${d.title[lang] || d.title.en} · ${period}` : (d.title[lang] || d.title.en)), h('br'),
        h('span', { class: 'm mono' }, `${t('deadline.due').replace('{date}', d.due)} · ${left}`)),
      h('span', { class: 'acts' }, h('a', { class: 'btn', href }, t('deadline.go')),
        h('button', { class: 'btn', type: 'button', onclick: async (e) => {
          e.currentTarget.disabled = true;
          try { await deadlineDone(d.id); reload(); } catch (err) { e.currentTarget.disabled = false; toast(err.message); }
        } }, t('deadline.sent'))));
  });
  return h('section', { class: 'panel mt-3', 'aria-labelledby': 'h-dl' },
    panelHead(t('deadline.title'), { id: 'h-dl' }), h('ul', { class: 'queue' }, rows));
}

async function render(quiet = false) {
  // a live refresh keeps the page as it is until the new data is in (no skeleton flash)
  if (!quiet) page.replaceChildren(h('div', { class: 'state', 'aria-busy': 'true' }, h('span', { class: 'skeleton' }), h('span', { class: 'skeleton', style: { width: '60%' } })));
  try {
    const data = await overview();
    const slots = { todo: slot(t('overview.todo')), drl: slot(sub('overview.drl', { n: 90 })), rooms: slot(t('overview.rooms')) };
    page.replaceChildren(
      pageHead(t('overview.title'), { style: { 'align-items': 'baseline', gap: '12px' } },
        h('span', { class: 'muted mono' }, dateTime(data.generated))),
      // replaceChildren() would print a null as the text "null" (no deadline left to show)
      ...[deadlinePanel(data.deadlines, render),
        kpis(data.modalities),
        h('div', { class: 'cols3 mt-3' },
          h('div', { class: 'col' }, alertQueue(data.alerts, data.generated, data.alerts_open), slots.todo),
          h('div', { class: 'col' }, slots.drl, slots.rooms),
          h('div', { class: 'col' }, feedHealth(data.feeds, data.generated), servicesPanel(), lookupPanel()))].filter(Boolean));
    fillMore(slots, Object.fromEntries(data.modalities.map((m) => [m.code, m.label])));
  } catch (err) {
    page.replaceChildren(h('div', { class: 'state' }, h('span', { class: 'tag alert' }, 'Error'), t('state.error'),
      h('span', { class: 'muted mono' }, err.message), h('button', { class: 'btn', type: 'button', onclick: render }, t('state.retry'))));
  }
}

// new studies or alerts: refetch (the overview itself is too heavy to stream every few seconds)
let pulse = null;
let busy = false;
const onPulse = async (p) => {
  const key = JSON.stringify(p);
  if (pulse === null) { pulse = key; return; }
  if (key === pulse || busy) return;
  if (page.contains(document.activeElement)) {  // someone is typing (lookup box): after that
    page.addEventListener('focusout', () => setTimeout(() => onPulse(p), 0), { once: true });
    return;
  }
  busy = true;
  try { dropCache(); await render(true); pulse = key; } finally { busy = false; }
};
render().then(() => live(['pulse', 'services'], { pulse: onPulse, services: drawServices }));
