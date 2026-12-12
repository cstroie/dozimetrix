"""Send a study's dose SR and summary SR to the PACS (C-STORE), by hand, one study at a time.

Only for a study known from image headers alone (no dose report from the device): it gains
a standard dose report, and a radiologist sees the summary (export/summary_sr.py). A study
whose device sent its own dose report is refused, here and again at the PACS: two dose
reports of one exam make other dose software count it twice.

Before sending, the PACS is asked (C-FIND) for the study:
* the patient and study attributes are taken from the PACS, not from our database: ours may
  have been corrected (national ID, HIS) or given an accession, and an object that disagrees
  with its study can be refused or quarantined by the PACS;
* a device dose report (an SR series not ours) stops the send;
* a series numbered like ours (dicom/own.py) but not ours stops it too.

Both objects go into one series of ours. Each version gets a SOP Instance UID derived from
its content: a PACS keeps, or refuses, a second object under a UID it holds, so a changed
summary (an alert acknowledged, the HIS answered) needs a new one; an unchanged one is not
sent again. Every send is recorded (``pacs_sr_send``); the API audits it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import logging
from dataclasses import dataclass, field

from pydicom import dcmwrite
from pydicom.dataset import Dataset
from pydicom.uid import generate_uid
from pynetdicom import AE
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import PacsSrSend, QRStudySeen, Study
from ..dicom import own
from ..export import rdsr, summary_sr
from . import qr

log = logging.getLogger(__name__)

DEVICE_REPORT_KINDS = ("ct_rdsr", "proj_rdsr")  # source_kind of a study the device reported
FROM_PACS = ("PatientID", "PatientName", "PatientBirthDate", "PatientSex", "AccessionNumber",
             "StudyDate", "StudyTime", "StudyID", "ReferringPhysicianName",
             "StudyDescription", "IssuerOfPatientID")
WARNING = {0xB000, 0xB006, 0xB007}  # stored, with coercion or elements discarded
DUPLICATE = 0x0111  # the PACS holds this SOP Instance UID already


class SendRefused(Exception):
    """The study may not be sent (the message says why, for the user)."""


@dataclass
class Outcome:
    sent: list[dict] = field(default_factory=list)  # {kind, sop, status, message}
    unchanged: list[str] = field(default_factory=list)  # kinds not sent: same content


def refusal(session: Session, st: Study, now: dt.datetime | None = None) -> str | None:
    """Why the study may not be sent, or None (before asking the PACS)."""
    from ..api.data import awaiting_dose_report

    if st.source_kind in DEVICE_REPORT_KINDS:
        return "the device sent its own dose report"
    if not st.events:
        return "no irradiation events"
    if st.id in awaiting_dose_report(session, [st.id], now or dt.datetime.now()):
        return "still waiting for the device's dose report"
    return None


def status(session: Session, st: Study, node: str | None,
           now: dt.datetime | None = None) -> dict:
    """For the study page: may it be sent (to `node`, the PACS's AE title), and what was
    sent before (latest first)."""
    sends = session.scalars(select(PacsSrSend).where(PacsSrSend.study_id == st.id)
                            .order_by(PacsSrSend.id.desc()).limit(6))
    return {"node": node,
            "why": refusal(session, st, now) if node else "no PACS node is configured",
            "sends": [{"kind": x.kind, "status": x.status, "message": x.message,
                       "by": x.sent_by, "at": x.sent_at.isoformat(timespec="minutes")}
                      for x in sends]}


def _series_uid(study_uid: str) -> str:
    return generate_uid(entropy_srcs=["dozimetrix-pacs-series", study_uid])


def _content_hash(ds: Dataset) -> str:
    """Of what the SR says: everything but its own identity and the time it was written."""
    copy = Dataset()
    for elem in ds:  # top level: shallow; nested sequences are encoded whole below
        if elem.keyword not in ("SOPInstanceUID", "ContentDate", "ContentTime",
                                "InstanceCreationDate", "InstanceCreationTime"):
            copy.add(elem)
    buf = io.BytesIO()
    dcmwrite(buf, copy, implicit_vr=False, little_endian=True)
    return hashlib.sha256(buf.getvalue()).hexdigest()


def _find_study(node: qr.Node, study_uid: str) -> tuple[Dataset | None, list[Dataset]]:
    """The PACS's study attributes, and its series (ours included)."""
    assoc = qr._assoc_find(node)
    try:
        q = Dataset()
        q.QueryRetrieveLevel = "STUDY"
        q.StudyInstanceUID = study_uid
        for k in FROM_PACS:
            setattr(q, k, "")
        studies = qr._find(assoc, q)
        s = Dataset()
        s.QueryRetrieveLevel = "SERIES"
        s.StudyInstanceUID = study_uid
        s.SeriesInstanceUID = s.Modality = s.SeriesNumber = s.SeriesDescription = ""
        series = qr._find(assoc, s)
    finally:
        assoc.release()
    return (studies[0] if studies else None), series


def _check_series(series: list[Dataset], ours: str) -> None:
    for r in series:
        mine = own.is_own_series(r.get("SeriesNumber"), r.get("SeriesDescription"))
        if str(r.get("Modality", "")).upper() == "SR" and not mine:
            raise SendRefused("the PACS holds a dose report (SR) for this study already")
        number = str(r.get("SeriesNumber", "") or "").strip()
        if number == str(own.SERIES_NUMBER) and str(r.SeriesInstanceUID) != ours:
            raise SendRefused(f"series number {own.SERIES_NUMBER} is taken in this study")


def objects(session: Session, st: Study, secret: bytes, page: dict,
            pacs_study: Dataset | None, now: dt.datetime) -> list[tuple[str, Dataset, str]]:
    """(kind, dataset, content hash) of the dose SR and the summary SR, ready to send."""
    dose = rdsr.build(st, secret, identified=True, now=now)
    summ = summary_sr.build(session, st, page, now=now)
    series = _series_uid(st.study_uid)
    out = []
    for kind, ds, number in (("dose", dose, 1), ("summary", summ, 2)):
        ds.SeriesInstanceUID, ds.InstanceNumber = series, number
        if pacs_study is not None:
            for k in FROM_PACS:
                if k in pacs_study:
                    setattr(ds, k, pacs_study.get(k))
        digest = _content_hash(ds)
        ds.SOPInstanceUID = generate_uid(entropy_srcs=["dozimetrix-pacs-sr", kind, digest])
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        out.append((kind, ds, digest))
    return out


def _last_hash(session: Session, study_id: int, kind: str) -> str | None:
    return session.scalar(
        select(PacsSrSend.content_hash)
        .where(PacsSrSend.study_id == study_id, PacsSrSend.kind == kind,
               PacsSrSend.status.in_(("stored", "warning")))
        .order_by(PacsSrSend.id.desc()).limit(1))


def _store(node: qr.Node, datasets: list[Dataset]) -> list[tuple[int | None, str]]:
    ae = AE(ae_title=node.calling_aet)
    ae.acse_timeout = ae.dimse_timeout = ae.network_timeout = node.timeout
    for uid in {str(ds.SOPClassUID) for ds in datasets}:
        ae.add_requested_context(uid, "1.2.840.10008.1.2.1")  # Explicit VR Little Endian
    assoc = ae.associate(node.host, node.port, ae_title=node.aet)
    if not assoc.is_established:
        raise ConnectionError(f"association with {node.aet}@{node.host}:{node.port} refused")
    out = []
    try:
        for ds in datasets:
            status = assoc.send_c_store(ds)
            code = status.Status if status else None
            out.append((code, str(status.get("ErrorComment", "") or "") if status else
                        "no answer"))
    finally:
        assoc.release()
    return out


def send(session: Session, st: Study, secret: bytes, node: qr.Node, node_name: str | None,
         page: dict, user: str | None, now: dt.datetime | None = None) -> Outcome:
    """Send the study's two SRs; raises SendRefused or ConnectionError. Records each send."""
    now = now or dt.datetime.now()
    why = refusal(session, st, now)
    if why:
        raise SendRefused(why)
    pacs_study, series = _find_study(node, st.study_uid)
    if pacs_study is None:
        raise SendRefused("the PACS does not hold this study")
    _check_series(series, _series_uid(st.study_uid))
    todo, out = [], Outcome()
    for kind, ds, digest in objects(session, st, secret, page, pacs_study, now):
        if _last_hash(session, st.id, kind) == digest:
            out.unchanged.append(kind)
        else:
            todo.append((kind, ds, digest))
    if not todo:
        return out
    answers = _store(node, [ds for _k, ds, _d in todo])
    stored = 0
    for (kind, ds, digest), (code, comment) in zip(todo, answers, strict=True):
        if code == 0x0000:
            status, msg = "stored", None
        elif code in WARNING:
            status, msg = "warning", f"0x{code:04X} {comment}".strip()
        elif code == DUPLICATE:
            status, msg = "stored", "the PACS held it already"
        else:
            status = "failed"
            msg = f"0x{code:04X} {comment}".strip() if code is not None else comment
        stored += status != "failed"
        session.add(PacsSrSend(study_id=st.id, kind=kind, sop_instance_uid=ds.SOPInstanceUID,
                               content_hash=digest, node=node_name, status=status,
                               message=(msg or None) and msg[:255], sent_by=user, sent_at=now))
        out.sent.append({"kind": kind, "sop": ds.SOPInstanceUID, "status": status,
                         "message": msg})
    seen = session.get(QRStudySeen, st.study_uid)
    if seen is not None and seen.retrieved_instances is not None and stored:
        # our objects make the study look grown: query/retrieve would read it again
        seen.retrieved_instances += stored
        if seen.instances is not None:
            seen.instances += stored
    session.flush()
    return out
