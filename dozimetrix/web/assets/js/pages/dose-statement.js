// The dose information a patient is given in writing with the result (Order MS 1255/2016
// art. 4): the patient, the examination and the dose quantities that apply. A document for the
// patient, so in the country pack's language whatever the interface language is. It names the patient: the
// page asks first, and the server needs the pid role and writes an audit entry.

import '../components/dx-shell.js';
import { h, clear, section, toast } from '../core/dom.js';
import { confirmDialog } from '../core/confirm.js';
import { doseStatement } from '../core/api.js';
import { smart } from '../core/format.js';
import { pack } from '../core/pack.js';

const page = document.getElementById('page');
const id = new URLSearchParams(location.search).get('id');

// the patient's language: the country pack's (Romanian under the ro pack, which also cites its law)
const P = await pack();
const T = {
  ro: {
    dap: 'Produsul doză-arie (DAP)', esak: 'Kerma în aer la suprafața de intrare (ESAK)',
    rp: 'Doza în punctul de referință (Ka,r)', mgd_right: 'Doza medie glandulară (MGD), sân drept',
    mgd_left: 'Doza medie glandulară (MGD), sân stâng', dlp: 'Produsul doză-lungime (DLP)',
    activity: 'Activitatea administrată',
    title: 'Informare privind doza de radiații primită',
    sub: 'Ordinul MS nr. 1255/2016, art. 4: valorile se comunică pacientului în scris, odată cu rezultatul examinării.',
    unit: 'Unitatea', patient: 'Pacient', pid: 'CNP', born: 'Data nașterii', exam: 'Examinarea', when: 'Data și ora', device: 'Aparat',
    dose: 'Doza', calculated: ' (calculată după anexa 2)', none: 'Pentru această examinare aparatul nu a transmis o mărime de doză.',
    note: 'Valorile descriu expunerea aparatului în timpul examinării și sunt folosite pentru optimizare; ele nu sunt doza efectivă a pacientului.',
    issued: 'Data eliberării: ', sign: '        Semnătura și parafa: ______________________', print: 'Tipărește', locale: 'ro-RO',
    noid: 'Lipsește studiul (?id=).', ask: 'Pagina conține numele și CNP-ul pacientului. Deschiderea ei se înscrie în jurnalul de audit.',
    askTitle: 'Date de identificare', open: 'Deschide', cancel: 'Anulează', cancelled: 'Anulat.',
    norole: 'Contul dumneavoastră nu are rolul pid (date de identificare).',
  },
  en: {
    dap: 'Dose-area product (DAP)', esak: 'Entrance surface air kerma (ESAK)',
    rp: 'Reference point air kerma (Ka,r)', mgd_right: 'Mean glandular dose (MGD), right breast',
    mgd_left: 'Mean glandular dose (MGD), left breast', dlp: 'Dose-length product (DLP)',
    activity: 'Administered activity',
    title: 'Information on the radiation dose received',
    sub: 'Directive 2013/59/Euratom, art. 58: information on the patient exposure forms part of the report of the procedure.',
    unit: 'Institution', patient: 'Patient', pid: 'Patient ID', born: 'Date of birth', exam: 'Examination', when: 'Date and time', device: 'Equipment',
    dose: 'Dose', calculated: ' (calculated)', none: 'The equipment reported no dose quantity for this examination.',
    note: 'The values describe the output of the equipment during the examination and are used for optimisation; they are not the patient\'s effective dose.',
    issued: 'Issued: ', sign: '        Signature: ______________________', print: 'Print', locale: undefined,
    noid: 'No study given (?id=).', ask: 'This page shows the patient\'s name and ID. Opening it is written to the audit log.',
    askTitle: 'Identifying data', open: 'Open', cancel: 'Cancel', cancelled: 'Cancelled.',
    norole: 'Your account does not have the pid role (identifying data).',
  },
};
const L = T[P.active.language] || T.en;

function row(k, v) {
  return h('tr', {}, h('th', { class: 'l' }, k), h('td', {}, v || '—'));
}

function draw(s) {
  const p = s.patient;
  const when = s.when ? s.when.replace('T', ' ') : '';
  clear(page).append(
    h('div', { class: 'panel statement' },
      h('div', { class: 'panel-body' },
        section(L.title, { level: 1, sub: L.sub },
        h('table', { class: 'stats' }, h('tbody', {},
          row(L.unit, s.institution), row(L.patient, p.name), row(L.pid, p.id), row(L.born, p.birth_date),
          row(L.exam, s.exam), row(L.when, when), row(L.device, s.device))),
        section(L.dose, {}, s.doses.length
          ? h('table', { class: 'stats' }, h('tbody', {}, s.doses.map((d) => h('tr', {},
            h('th', { class: 'l' }, L[d.key] || d.label, d.note === 'calculated' ? h('span', { class: 'muted small' }, L.calculated) : null),
            h('td', { class: 'mono r' }, smart(d.value)), h('td', {}, d.unit)))))
          : h('p', { class: 'muted' }, L.none)),
        h('p', { class: 'muted small mt-4' }, L.note),
        h('p', { class: 'mt-5' }, L.issued, new Date().toLocaleDateString(L.locale), L.sign)))),
    h('div', { class: 'row mt-3 no-print' }, h('button', { class: 'btn primary', type: 'button', onclick: () => window.print() }, L.print)));
}

async function init() {
  if (!id) { clear(page).append(h('p', { class: 'error' }, L.noid)); return; }
  const ok = await confirmDialog(L.ask, { title: L.askTitle, label: L.open, cancel: L.cancel });
  if (!ok) { clear(page).append(h('p', { class: 'muted' }, L.cancelled)); return; }
  try { draw(await doseStatement(id)); } catch (e) {
    clear(page).append(h('p', { class: 'error' }, e.message.includes('pid') ? L.norole : e.message));
    toast(e.message);
  }
}

init();
