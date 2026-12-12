// "Re-analyze", "Re-fetch" and "Send dose SR to PACS" buttons of a study page (admin; the
// server enforces the role). The PACS button shows only for a study it may send (s.pacs_sr.why
// empty: header-only, a PACS node configured).
import { h, toast } from '../core/dom.js';
import { confirmDialog } from '../core/confirm.js';
import { reanalyzeStudy, refetchStudy, sendPacsSr, isSample } from '../core/api.js';
import { t } from '../core/i18n.js';

const tf = (key, vars) => Object.entries(vars).reduce((x, [k, v]) => x.replaceAll(`{${k}}`, v), t(key));

function pacsButton(s) {
  const p = s.pacs_sr;
  if (!p || p.why) return null;
  const last = p.sends && p.sends[0];
  const title = t('study.pacssr.title') + (last ? '. ' + tf('study.pacssr.last', { at: last.at.replace('T', ' '), by: last.by || '–', status: last.status }) : '');
  const b = h('button', { class: 'btn no-print', type: 'button', title }, t('study.pacssr'));
  b.addEventListener('click', async () => {
    if (!(await confirmDialog(tf('study.pacssr.confirm', { node: p.node || 'PACS' }), { title: t('study.pacssr.head'), label: t('study.pacssr.send') }))) return;
    b.disabled = true;
    try {
      const r = await sendPacsSr(s.id);
      const failed = r.sent.filter((x) => x.status === 'failed');
      if (failed.length) toast(tf('study.pacssr.failed', { msg: failed.map((x) => x.message || x.kind).join('; ') }));
      else if (!r.sent.length) toast(t('study.pacssr.unchanged'));
      else toast(tf('study.pacssr.sent', { n: r.sent.map((x) => x.kind).join(', ') }));
    } catch (e) { toast(e.message); }
    b.disabled = false;
  });
  return b;
}

export function studyActions(s) {
  if (isSample) return null;
  const analyze = h('button', { class: 'btn no-print', type: 'button',
    title: 'Classify and derive this study again from its stored data' }, 'Re-analyze');
  const fetch = h('button', { class: 'btn no-print', type: 'button',
    title: 'Delete this study and retrieve it from the PACS again' }, 'Re-fetch');
  analyze.addEventListener('click', async () => {
    analyze.disabled = true;
    try { await reanalyzeStudy(s.id); toast('Re-analyzed'); setTimeout(() => location.reload(), 600); } catch (e) { toast(e.message); analyze.disabled = false; }
  });
  fetch.addEventListener('click', async () => {
    if (!(await confirmDialog('Delete this study and retrieve it from the PACS again? It is missing until the retrieval finishes.', { title: 'Re-fetch study', label: 'Re-fetch' }))) return;
    fetch.disabled = true;
    try { await refetchStudy(s.id); toast('Re-fetch started: the study returns when it is imported again'); } catch (e) { toast(e.message); fetch.disabled = false; }
  });
  return h('span', { class: 'no-print', style: { display: 'inline-flex', gap: '6px' } }, pacsButton(s), analyze, fetch);
}
