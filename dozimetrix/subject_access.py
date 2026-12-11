"""Subject access: everything stored about one patient, for a request under GDPR Art. 15.

Read-only. Finding the patient is by the patient ID as received (e.g. the national ID) or by
the pseudonym (P-XXXXX-XXXXX). The caller writes the audit row: the file holds identifiers.
Erasure is deliberately not offered here: dose records fall under the legal retention duty
for medical exposures, which is the controller's decision, not the program's.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .db.models import (
    Alert,
    Event,
    Followup,
    HisLookup,
    ImageGrade,
    ImageQuality,
    Patient,
    Study,
    StudyIndication,
)

FORMAT = "dozimetrix-subject-access/1"


def find(session: Session, key: str) -> list[Patient]:
    key = (key or "").strip()
    if not key:
        return []
    return list(session.scalars(select(Patient).where(or_(
        Patient.patient_id == key, Patient.pseudo_id == key.upper())).order_by(Patient.id)))


def _row(obj, skip: tuple[str, ...] = ()) -> dict:
    out = {}
    for c in obj.__table__.columns:
        if c.name in skip:
            continue
        v = getattr(obj, c.name)
        out[c.name] = v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else \
            str(v) if v is not None and not isinstance(v, (int, float, bool, str, dict, list)) else v
    return out


def export(session: Session, patient: Patient) -> dict:
    """The patient's row, and per study its row, events, alerts, follow-ups, indications and
    image-quality results and grades."""
    studies = []
    for st in session.scalars(select(Study).where(Study.patient_id == patient.id)
                              .order_by(Study.study_datetime, Study.id)):
        sid = st.id
        studies.append({
            **_row(st),
            "events": [_row(e) for e in session.scalars(
                select(Event).where(Event.study_id == sid).order_by(Event.id))],
            "alerts": [_row(a) for a in session.scalars(
                select(Alert).where(Alert.study_id == sid).order_by(Alert.id))],
            "followups": [_row(f) for f in session.scalars(
                select(Followup).where(Followup.study_id == sid).order_by(Followup.id))],
            "indications": [_row(i) for i in session.scalars(
                select(StudyIndication).where(StudyIndication.study_id == sid))],
            "his_lookup": [_row(h) for h in session.scalars(
                select(HisLookup).where(HisLookup.study_id == sid))],
            "image_quality": [_row(q) for q in session.scalars(
                select(ImageQuality).where(ImageQuality.study_id == sid)
                .order_by(ImageQuality.id))],
            "image_grades": [_row(g) for g in session.scalars(
                select(ImageGrade).where(ImageGrade.study_id == sid).order_by(ImageGrade.id))],
        })
    return {"format": FORMAT, "made": dt.datetime.now().isoformat(timespec="seconds"),
            "patient": _row(patient, skip=("legacy_sha256",)), "studies": studies,
            "not_included": ["DICOM objects kept in the spool (failed/, archive/) and backups",
                             "images in the image-quality cache (deleted after 24 h)",
                             "the audit log entries naming the patient's studies"]}
