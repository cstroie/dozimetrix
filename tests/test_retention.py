"""Identifier retention: old patients lose their identifiers, doses and pseudonyms stay, a
returning patient is linked again, and it is off unless a period is set."""

import datetime as dt

import pytest
from sqlalchemy import select

from dozimetrix import maintenance, retention, siteconf
from dozimetrix.db.models import AuditLog, HisLookup, Patient, Study
from dozimetrix.ingest.identity import patient_key
from dozimetrix.ingest.store import Store
from dozimetrix.security import pseudonym

SECRET = b"r" * 32
NOW = dt.datetime(2026, 12, 1, 12)
OLD_ID, NEW_ID = "SYNTH-OLD-001", "SYNTH-NEW-002"  # synthetic identifiers


def _patient(session, pid, when):
    h = patient_key(pid)
    p = Patient(patient_id=pid, name="SYNTHETIC^PATIENT", birth_date=dt.date(2000, 1, 1),
                legacy_sha256=h, pseudo_id=pseudonym(SECRET, h), sex="F",
                demo_conflict="birth dicom=2000-01-01 vs cnp=2000-01-02")
    session.add(p)
    session.flush()
    st = Study(study_uid=f"9.9.{pid}", patient_id=p.id, modality="CT", study_datetime=when,
               accession=f"ACC-{pid}", source_kind="test", total_dlp=321.0, age_days=3650)
    session.add(st)
    session.flush()
    session.add(HisLookup(study_id=st.id, his_patient_id="H1", request_id="R1"))
    session.flush()
    return p, st


def test_old_patients_lose_identifiers_only(session):
    old, old_st = _patient(session, OLD_ID, dt.datetime(2015, 3, 1))
    new, new_st = _patient(session, NEW_ID, dt.datetime(2025, 3, 1))
    pseudo = old.pseudo_id
    out = retention.apply(session, 10, now=NOW)
    assert out["patients"] == 1 and out["studies"] == 1
    session.expire_all()
    assert (old.patient_id, old.name, old.birth_date, old.legacy_sha256, old.demo_conflict) == \
        (None, None, None, None, None)
    assert old.pseudo_id == pseudo and old.sex == "F"
    assert old_st.accession is None and old_st.total_dlp == 321.0 and old_st.age_days == 3650
    his = session.scalar(select(HisLookup).filter_by(study_id=old_st.id))
    assert his.his_patient_id is None and his.request_id is None
    assert new.patient_id == NEW_ID and new_st.accession == f"ACC-{NEW_ID}"
    row = session.scalar(select(AuditLog).filter_by(action="retention.identifiers"))
    assert row.detail["patients"] == 1 and OLD_ID not in str(row.detail)
    assert retention.apply(session, 10, now=NOW)["patients"] == 0  # nothing left to do


def test_returning_patient_is_linked_again(session):
    old, _ = _patient(session, OLD_ID, dt.datetime(2015, 3, 1))
    retention.apply(session, 10, now=NOW)
    again = Store(session, SECRET).patient({"patient_id": OLD_ID})
    assert again.id == old.id and again.patient_id == OLD_ID


def test_limits_and_off_by_default(session):
    with pytest.raises(retention.RetentionError):
        retention.apply(session, 2, now=NOW)
    with pytest.raises(siteconf.SiteConfError):
        siteconf.clean({"identifier_retention_years": 3})
    assert siteconf.clean({"identifier_retention_years": 0}) == {"identifier_retention_years": None}
    _patient(session, OLD_ID, dt.datetime(1990, 3, 1))
    assert maintenance._identifier_retention(session) == {"skipped": "off (Admin → Settings)"}
    assert session.scalar(select(Patient)).patient_id == OLD_ID


def test_dispute_keeps_studies_out_of_drl_statistics(session):
    from dozimetrix import disputes

    p, st = _patient(session, OLD_ID, dt.datetime(2025, 3, 1))
    with pytest.raises(disputes.DisputeError):
        disputes.set_dispute(session, p, "  ")
    assert disputes.set_dispute(session, p, "weight contested") == 1
    assert st.drl_exclusion == "disputed"
    assert disputes.listing(session)[0]["note"] == "weight contested"
    assert disputes.clear_dispute(session, p) == 1
    assert st.drl_exclusion is None and p.dispute_at is None
