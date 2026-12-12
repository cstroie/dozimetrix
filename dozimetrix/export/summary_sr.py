"""The dose and quality summary of a study, as a Basic Text SR that PACS viewers show as text.

Sent with the dose SR (export/rdsr.py) into the study's own Dozimetrix series (dicom/own.py),
for a radiologist reading the study: what the study page says, in words.

* **Dose:** the totals, the DRL each exposure or CT series is held against, the fluoroscopy
  alert levels;
* **Patient size:** weight and height and where they came from;
* **HIS order:** only a sure match (the accession, or a score of at least ``HIS_MIN_SCORE``):
  a wrong order's indication must not reach another patient's study. A weaker match is
  named, not shown;
* **Image quality:** the automatic analysis of DX/CR images, said to be unvalidated;
* **Alerts and checks:** the study's alerts and the data-quality findings.

The content is the study page's (api/data.py ``study_page``), so the two cannot disagree.
Built from what is stored at the time: the content changes as alerts are acknowledged or
the HIS answers, so the sender gives every version its own SOP Instance UID.
The language is the active country pack's (``pack.language``).
"""

from __future__ import annotations

import datetime as dt

from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.sequence import Sequence
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from .. import __version__, pack
from ..db.models import SizeSource, Study
from ..dicom import own
from .rdsr import _code, _item

BASIC_TEXT_SR = "1.2.840.10008.5.1.4.1.1.88.11"
LOCAL = "99DOZIMETRIX"
MAX_FLUORO_EVENTS = 12  # RF/XA: more events than this are summed up, not listed
HIS_MIN_SCORE = 0.8  # an order written within ~14 h before the exam, alone in its window
COMMENT = ("121106", "DCM", "Comment")

T = {
    "en": {
        "title": "Dose and quality summary",
        "note": "Compiled by Dozimetrix {v} on {d} from the stored dose data, the HIS order "
                "and the automatic image analysis. Not a medical report.",
        "dose": "Dose", "size": "Patient size", "his": "HIS order",
        "iq": "Image quality", "alerts": "Alerts", "checks": "Data checks",
        "exam": "Examination", "indication": "Indication",
        "dap": "DAP total", "kar": "Air kerma at the reference point",
        "fluoro": "Fluoroscopy time", "psd": "Peak skin dose (estimate)",
        "dlp": "DLP total", "ctdi": "CTDIvol (highest)", "agd_l": "AGD left",
        "agd_r": "AGD right", "activity": "Administered activity",
        "eff": "Effective dose (population estimate, DLP × k)", "n": "Irradiation events",
        "alert_level": "alert level", "drl": "DRL", "no_dap": "DAP not reported",
        "weight": "Weight", "height": "Height", "none": "not recorded",
        "order": "Order", "ordered": "written", "ward": "Ward", "priority": "Priority",
        "requester": "Requested by", "guideline": "Guideline", "procedure": "Procedure",
        "pregnant": "Pregnant", "yes": "yes", "no": "no",
        "matched": "Matched to the study with score {s}.",
        "weak": "An order was matched with low confidence (score {s}); it is not shown.",
        "iq_note": "Automatic analysis, not validated against readers' grades; a hint, "
                   "not a verdict.",
        "image": "Image", "score": "score",
        "ack": "acknowledged", "open": "open",
    },
    "ro": {
        "title": "Rezumat doză și calitate",
        "note": "Întocmit de Dozimetrix {v} la {d} din datele de doză stocate, fișa de "
                "solicitare din HIS și analiza automată a imaginilor. Nu este un raport "
                "medical.",
        "dose": "Doză", "size": "Dimensiunile pacientului", "his": "Solicitare HIS",
        "iq": "Calitatea imaginii", "alerts": "Alerte", "checks": "Verificări ale datelor",
        "exam": "Examinare", "indication": "Indicație",
        "dap": "DAP total", "kar": "Kerma în aer la punctul de referință",
        "fluoro": "Timp de fluoroscopie", "psd": "Doza maximă la piele (estimare)",
        "dlp": "DLP total", "ctdi": "CTDIvol (maxim)", "agd_l": "AGD stânga",
        "agd_r": "AGD dreapta", "activity": "Activitate administrată",
        "eff": "Doza efectivă (estimare populațională, DLP × k)", "n": "Evenimente de iradiere",
        "alert_level": "nivel de alertă", "drl": "NRD", "no_dap": "DAP neraportat",
        "weight": "Greutate", "height": "Înălțime", "none": "neînregistrat",
        "order": "Solicitare", "ordered": "scrisă", "ward": "Secția", "priority": "Prioritate",
        "requester": "Solicitată de", "guideline": "Ghid", "procedure": "Procedura",
        "pregnant": "Sarcină", "yes": "da", "no": "nu",
        "matched": "Asociată studiului cu scorul {s}.",
        "weak": "O solicitare a fost asociată cu încredere scăzută (scor {s}); nu este "
                "afișată.",
        "iq_note": "Analiză automată, nevalidată față de evaluările medicilor; un indiciu, "
                   "nu un verdict.",
        "image": "Imaginea", "score": "scor",
        "ack": "confirmată", "open": "deschisă",
    },
}

SOURCES = {
    "en": {SizeSource.measured: "measured before the exam",
           SizeSource.chart_same_day: "HIS, written the same day",
           SizeSource.chart_72h: "HIS, written within 72 h",
           SizeSource.his_chart_undated: "HIS patient record, undated",
           SizeSource.dicom_unknown: "image header, source unknown",
           SizeSource.imported: "imported, source unknown",
           SizeSource.estimated_reference: "estimated (growth reference)",
           SizeSource.estimated_visual: "estimated (visual)"},
    "ro": {SizeSource.measured: "măsurată înaintea examinării",
           SizeSource.chart_same_day: "HIS, scrisă în aceeași zi",
           SizeSource.chart_72h: "HIS, scrisă în ultimele 72 h",
           SizeSource.his_chart_undated: "fișa pacientului din HIS, nedatată",
           SizeSource.dicom_unknown: "antetul imaginii, sursă necunoscută",
           SizeSource.imported: "importată, sursă necunoscută",
           SizeSource.estimated_reference: "estimată (referință de creștere)",
           SizeSource.estimated_visual: "estimată (vizual)"},
}


def _n(v, digits=2) -> str:
    """A number as a person reads it: at most `digits` decimals, three significant digits
    below 1 (0.0004 Gy is not "0"), no trailing zeros."""
    if v is None:
        return "–"
    v = float(v)
    s = f"{v:.3g}" if 0 < abs(v) < 1 else f"{v:.{digits}f}"
    if "e" in s:
        s = f"{v:.6f}"
    s = s.rstrip("0").rstrip(".") if "." in s else s
    return s or "0"


def _pct(v, ref) -> str:
    return f" = {round(100 * v / ref)} %" if v is not None and ref else ""


def _section(key: str, heading: str, lines: list[str]) -> Dataset | None:
    lines = [x for x in lines if x]
    if not lines:
        return None
    return _item("CONTAINER", (key, LOCAL, heading),
                 children=[_item("TEXT", COMMENT, x) for x in lines])


def _dose(t: dict, page: dict) -> list[str]:
    out = []
    exams = [e for e in page.get("exams") or [] if e.get("study") or e.get("events")]
    if exams:
        e = exams[0]
        out.append(f"{t['exam']}: {e['meaning']} ({e['code']})")
    tot = page.get("totals") or {}
    thr = page.get("thresholds") or {}
    for key, label, unit, limit in (
            ("dap_gycm2", "dap", "Gy·cm²", thr.get("dap_gycm2")),
            ("kar_gy", "kar", "Gy", thr.get("kar_gy")),
            ("fluoro_s", "fluoro", "s", None), ("peak_skin_mgy", "psd", "mGy", None),
            ("dlp_mgycm", "dlp", "mGy·cm", None), ("ctdivol_max", "ctdi", "mGy", None),
            ("agd_left_mgy", "agd_l", "mGy", None), ("agd_right_mgy", "agd_r", "mGy", None),
            ("activity_mbq", "activity", "MBq", None)):
        v = tot.get(key)
        if v is not None:
            lim = f" ({t['alert_level']} {_n(limit)} {unit}{_pct(v, limit)})" if limit else ""
            out.append(f"{t[label]}: {_n(v, 3)} {unit}{lim}")
    eff = tot.get("effective_dose")
    if eff and eff.get("msv") is not None:
        out.append(f"{t['eff']}: {_n(eff['msv'])} mSv")
    if tot.get("n_events"):
        out.append(f"{t['n']}: {tot['n_events']}")
    events = page.get("events") or []
    if page.get("modality") in ("RF", "XA") and len(events) > MAX_FLUORO_EVENTS:
        return out  # a fluoroscopy run's dozens of events: the totals say it
    for ev in events:
        line = _event(t, ev)
        if line:
            out.append(line)
    return out


def _event(t: dict, ev: dict) -> str | None:
    if ev.get("localizer"):
        return None
    drl = ev.get("drl") or {}
    when = (ev.get("time") or "")[11:16]
    head = " ".join(x for x in (f"#{ev.get('no')}", when, ev.get("protocol") or "",
                                f"[{ev['projection']}]" if ev.get("projection") else "") if x)
    src = drl.get("source") or {}
    if "dlp" in drl or "ctdivol" in drl:  # CT series
        parts = []
        for key, label, unit in (("ctdivol", "CTDIvol", "mGy"), ("dlp", "DLP", "mGy·cm")):
            v, ref = ev.get(key), drl.get(key)
            if v is None:
                continue
            ref_s = f" ({t['drl']} {_n(ref)}{_pct(v, ref)})" if ref else ""
            parts.append(f"{label} {_n(v)} {unit}{ref_s}")
        if ev.get("ssde_mgy") is not None:
            parts.append(f"SSDE {_n(ev['ssde_mgy'])} mGy")
        if not parts:
            return None
        where = src.get("dlp") or src.get("ctdivol") if isinstance(src, dict) else src
        return f"{head}: {', '.join(parts)}" + (f" — {where}" if where else "")
    parts = []
    ref = drl.get("dap")
    if ev.get("dap_gycm2") is not None:
        ref_s = f" ({t['drl']} {_n(ref)} Gy·cm², {src.get('dap')}{_pct(ev['dap_gycm2'], ref)})" \
            if ref else ""
        parts.append(f"DAP {_n(ev['dap_gycm2'], 4)} Gy·cm²{ref_s}")
    elif ref:
        parts.append(f"{t['no_dap']} ({t['drl']} {_n(ref)} Gy·cm², {src.get('dap')})")
    for key, label in (("kvp", "kV"), ("mas", "mAs")):
        if ev.get(key) is not None:
            parts.append(f"{_n(ev[key], 1)} {label}")
    for key, label in (("exposure_index", "EI"), ("deviation_index", "DI")):
        if ev.get(key) is not None:
            parts.append(f"{label} {_n(ev[key], 1)}")
    return f"{head}: {', '.join(parts)}" if parts else None


def _size(t: dict, lang: str, st: Study) -> list[str]:
    src = SOURCES[lang]
    w = (f"{_n(st.weight_kg, 1)} kg — {src.get(st.weight_source, t['none'])}"
         if st.weight_kg else t["none"])
    h = (f"{round(st.height_m * 100)} cm — {src.get(st.height_source, t['none'])}"
         if st.height_m else t["none"])
    return [f"{t['weight']}: {w}", f"{t['height']}: {h}"]


def _his(t: dict, page: dict) -> list[str]:
    his = page.get("his") or {}
    r, score = his.get("request"), his.get("score")
    if r is None or his.get("other_person"):
        return []
    if score is None or score < HIS_MIN_SCORE:
        return [t["weak"].format(s=_n(score))]
    out = [f"{t['order']}: {r['id']}" + (f" ({t['ordered']} {r['ordered'].replace('T', ' ')})"
                                         if r.get("ordered") else "")]
    for key, label in (("procedure", "procedure"), ("ward", "ward"), ("priority", "priority"),
                       ("requester", "requester"), ("indication", "indication"),
                       ("guideline", "guideline")):
        if r.get(key):
            out.append(f"{t[label]}: {r[key]}")
    if r.get("pregnant") is not None:
        out.append(f"{t['pregnant']}: {t['yes'] if r['pregnant'] else t['no']}")
    out.append(t["matched"].format(s=_n(score)))
    return out


def _iq(t: dict, page: dict) -> list[str]:
    iq = page.get("image_quality") or {}
    images = [im for im in iq.get("images") or [] if im.get("level")]
    if not images:
        return []
    out = [t["iq_note"]]
    for i, im in enumerate(images, 1):
        parts = [f"{im.get('label') or im['level']}"
                 + (f" ({t['score']} {_n(im['overall'], 0)})" if im.get("overall") is not None
                    else "")]
        for key, label in (("ei", "EI"), ("di", "DI")):
            if im.get(key) is not None:
                parts.append(f"{label} {_n(im[key], 1)}")
        line = f"{t['image']} {i}: " + ", ".join(parts)
        if im.get("suggestions"):
            line += ". " + "; ".join(str(x) for x in im["suggestions"])
        out.append(line)
    return out


def _alerts(t: dict, page: dict) -> list[str]:
    out = []
    for a in page.get("alerts") or []:
        state = t["ack"] if a.get("status") == "acknowledged" else t["open"]
        out.append(f"[{a.get('level')}] {a.get('name')}: {a.get('text')} ({state})")
    return out


def _checks(page: dict) -> list[str]:
    return [f"[{q.get('severity')}] {q.get('title')}" + (f": {q['detail']}" if q.get("detail")
                                                         else "")
            for q in page.get("quality") or []]


def build(session, st: Study, page: dict, *, now: dt.datetime | None = None) -> Dataset:
    """The summary SR of `st`, from `page` (api/data.py ``study_page``). Identified: it goes
    into the study's own PACS entry; the sender sets the patient and study attributes from
    the PACS and the SOP Instance UID from the content."""
    now = now or dt.datetime.now()
    lang = pack.active(session).language if pack.active(session).language in T else "en"
    t = T[lang]
    pat, d = st.patient, st.device

    ds = Dataset()
    ds.SOPClassUID = BASIC_TEXT_SR
    ds.SOPInstanceUID = generate_uid()  # replaced by the sender (content-derived)
    ds.StudyInstanceUID = st.study_uid
    ds.AccessionNumber = "" if st.accession_is_hashed else (st.accession or "")
    ds.PatientID = (pat.patient_id if pat else "") or ""
    ds.PatientName = (pat.name if pat else "") or ""
    ds.PatientBirthDate = pat.birth_date.strftime("%Y%m%d") if pat and pat.birth_date else ""
    ds.PatientSex = (pat.sex if pat and pat.sex in ("M", "F", "O") else "") or ""
    ds.ReferringPhysicianName = st.referring_physician or ""
    when = st.study_datetime or now
    ds.StudyDate, ds.StudyTime = when.strftime("%Y%m%d"), when.strftime("%H%M%S")
    ds.ContentDate, ds.ContentTime = now.strftime("%Y%m%d"), now.strftime("%H%M%S")
    ds.StudyID = ""
    ds.StudyDescription = st.study_description or ""
    ds.Modality = "SR"
    ds.SeriesInstanceUID = ""  # the sender's: the same series as the dose SR
    ds.SeriesNumber = own.SERIES_NUMBER
    ds.SeriesDescription = own.SERIES_DESCRIPTION
    ds.InstanceNumber = 2
    ds.Manufacturer = (d.manufacturer if d else "") or ""
    ds.ManufacturerModelName = (d.model_name if d else "") or ""
    ds.StationName = (d.station_name if d else "") or ""
    ds.InstitutionName = (d.institution_name if d else "") or ""
    ds.SoftwareVersions = f"{own.SOFTWARE} {__version__}"
    ds.ReferencedPerformedProcedureStepSequence = Sequence([])
    ds.PerformedProcedureCodeSequence = Sequence([])
    ds.CompletionFlag, ds.VerificationFlag = "COMPLETE", "UNVERIFIED"
    ds.ValueType = "CONTAINER"
    ds.ContinuityOfContent = "SEPARATE"
    ds.ConceptNameCodeSequence = Sequence([_code("DZ-SUMMARY", LOCAL, t["title"])])

    content = [_item("TEXT", COMMENT, t["note"].format(v=__version__,
                                                       d=now.strftime("%Y-%m-%d %H:%M")))]
    for key, heading, lines in (("DZ-DOSE", t["dose"], _dose(t, page)),
                                ("DZ-SIZE", t["size"], _size(t, lang, st)),
                                ("DZ-HIS", t["his"], _his(t, page)),
                                ("DZ-IQ", t["iq"], _iq(t, page)),
                                ("DZ-ALERTS", t["alerts"], _alerts(t, page)),
                                ("DZ-CHECKS", t["checks"], _checks(page))):
        sec = _section(key, heading, lines)
        if sec is not None:
            content.append(sec)
    ds.ContentSequence = Sequence(content)

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = BASIC_TEXT_SR
    meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = generate_uid(entropy_srcs=["dozimetrix", __version__])
    meta.ImplementationVersionName = f"DOZIMETRIX_{__version__}"[:16]
    ds.file_meta = meta
    ds.SpecificCharacterSet = "ISO_IR 192"
    return ds


def lines(ds: Dataset) -> list[str]:
    """The SR as text lines (headings and their lines), as a viewer would show it."""
    out = []

    def walk(items, depth):
        for it in items:
            name = it.ConceptNameCodeSequence[0].CodeMeaning
            if it.ValueType == "CONTAINER":
                out.append("  " * depth + name)
                walk(it.get("ContentSequence") or [], depth + 1)
            elif it.ValueType == "TEXT":
                out.append("  " * depth + str(it.TextValue))
    walk(ds.ContentSequence, 0)
    return out
