"""A patient contests their data (GDPR Art. 16, rectification; Art. 18, restriction).

While the dispute is open, the patient's studies carry the DRL exclusion "disputed": local DRLs,
the DRL comparison, the DRL returns and the charts that keep to DRL-eligible studies leave them
out. They stay in the activity counts of the statutory returns (the legal obligation, Art.
18(2)) and in the alerts (the patient's protection). Weights and heights are corrected through
the audited import (``sizes_import``); other values come from the modality and are checked
there. Clearing the dispute gives the studies back their weight-based exclusions, if any.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import Patient, Study

EXCLUSION = "disputed"


class DisputeError(ValueError):
    pass


def set_dispute(session: Session, patient: Patient, note: str,
                now: dt.datetime | None = None) -> int:
    note = (note or "").strip()
    if not note:
        raise DisputeError("say what is contested")
    patient.dispute_note = note[:255]
    patient.dispute_at = now or dt.datetime.now()
    n = 0
    for st in session.scalars(select(Study).where(Study.patient_id == patient.id)):
        st.drl_exclusion = EXCLUSION
        n += 1
    session.flush()
    return n


def clear_dispute(session: Session, patient: Patient) -> int:
    from . import growth

    patient.dispute_note = patient.dispute_at = None
    ids = []
    for st in session.scalars(select(Study).where(Study.patient_id == patient.id,
                                                  Study.drl_exclusion == EXCLUSION)):
        st.drl_exclusion = None
        ids.append(st.id)
    session.flush()
    if ids:
        growth.apply_exclusions(session, ids)
    return len(ids)


def listing(session: Session) -> list[dict]:
    rows = session.scalars(select(Patient).where(Patient.dispute_at.is_not(None))
                           .order_by(Patient.dispute_at))
    return [{"pseudo_id": p.pseudo_id, "note": p.dispute_note,
             "since": p.dispute_at.isoformat(timespec="minutes")} for p in rows]
