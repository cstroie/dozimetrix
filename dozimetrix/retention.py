"""Identifier retention: after a number of years without a new study, a patient's direct
identifiers are removed; the doses stay (GDPR Art. 5(1)(e), storage limitation).

What goes: the patient ID (e.g. the CNP), its issuer, name and birth date, the unkeyed hash of
the ID (``legacy_sha256``: a national ID can be found again from it by trying them all), the
notes that quote demographics, the accession numbers of the patient's studies and the HIS
identifiers fetched for them.

What stays: the keyed pseudonym, sex, each study's age, size, doses, alerts and texts, so DRL
statistics and reports do not change. The records stay pseudonymous, not anonymous: the
pseudonym is a keyed hash, and whoever holds the site secret and the patient's ID can link a
new study to it. That is how a returning patient is recognised (``ingest.store``).

Off unless the controller sets a period (Admin → Settings): how long dose records keep their
identifiers is the controller's decision under national law, not the program's.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .db.models import AuditLog, HisLookup, Patient, Study

MIN_YEARS = 5  # below this, the legal retention duty for medical exposures is almost surely not met
MAX_YEARS = 100


class RetentionError(ValueError):
    pass


def due(session: Session, years: int, now: dt.datetime | None = None) -> list[int]:
    """Patients that still carry identifiers and whose newest study is older than ``years``."""
    cutoff = _cutoff(years, now)
    newest = (select(Study.patient_id, func.max(Study.study_datetime).label("last"))
              .where(Study.patient_id.is_not(None)).group_by(Study.patient_id).subquery())
    q = (select(Patient.id).join(newest, newest.c.patient_id == Patient.id)
         .where(newest.c.last < cutoff,
                (Patient.patient_id.is_not(None)) | (Patient.legacy_sha256.is_not(None))
                | (Patient.name.is_not(None)) | (Patient.birth_date.is_not(None))))
    return list(session.scalars(q))


def _cutoff(years: int, now: dt.datetime | None) -> dt.datetime:
    now = now or dt.datetime.now()
    try:
        return now.replace(year=now.year - years)
    except ValueError:  # 29 February
        return now.replace(year=now.year - years, day=28)


def apply(session: Session, years: int, now: dt.datetime | None = None,
          force: bool = False, batch: int = 1000) -> dict:
    """Remove the identifiers of the patients ``due``; one audit row with the counts, never an
    identifier. ``years`` under ``MIN_YEARS`` is refused unless ``force``."""
    if not force and not MIN_YEARS <= years <= MAX_YEARS:
        raise RetentionError(f"retention is {MIN_YEARS} to {MAX_YEARS} years")
    ids = due(session, years, now)
    studies = 0
    for i in range(0, len(ids), batch):
        part = ids[i:i + batch]
        session.execute(update(Patient).where(Patient.id.in_(part)).values(
            patient_id=None, issuer=None, name=None, birth_date=None, legacy_sha256=None,
            demo_conflict=None))
        sids = list(session.scalars(select(Study.id).where(Study.patient_id.in_(part))))
        if sids:
            studies += session.execute(update(Study).where(Study.id.in_(sids)).values(
                accession=None, accession_is_hashed=False)).rowcount or 0
            session.execute(update(HisLookup).where(HisLookup.study_id.in_(sids)).values(
                his_patient_id=None, request_id=None))
    result = {"years": years, "cutoff": _cutoff(years, now).date().isoformat(),
              "patients": len(ids), "studies": studies}
    if ids:
        session.add(AuditLog(username=None, action="retention.identifiers",
                             target=f"patients:{len(ids)}", detail=result))
    return result
