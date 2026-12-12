"""The study page's overview of the patient's other studies (data.patient_studies)."""

import datetime as dt

import pytest

from dozimetrix.api import data
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import Device, Patient, Study
from dozimetrix.db.session import make_engine, make_sessionmaker

T0 = dt.datetime(2026, 1, 10, 9, 0)


@pytest.fixture
def session(tmp_path):
    url = f"sqlite:///{tmp_path / 'ps.sqlite3'}"
    upgrade(url)
    with make_sessionmaker(make_engine(url))() as s:
        yield s


def _study(s, n, patient, modality="CT", days=0, **kw):
    st = Study(study_uid=f"1.2.9.{n}", accession=f"X{n}", modality=modality,
               patient_id=patient.id if patient else None, source_kind="test",
               study_datetime=None if days is None else T0 + dt.timedelta(days=days), **kw)
    s.add(st)
    s.flush()
    return st


def test_earlier_and_later_studies_of_the_same_patient(session):
    s = session
    dev = Device(display_name="Scanner", identity_key="k", is_local=True)
    a = Patient(patient_id="A-1", name="TEST^A", pseudo_id="P-AAAAA-00001", birth_date=dt.date(1970, 1, 1))
    b = Patient(patient_id="B-1", name="TEST^B", pseudo_id="P-BBBBB-00001")
    s.add_all([dev, a, b])
    s.flush()
    first = _study(s, 1, a, "DX", days=0, device_id=dev.id, total_dap=0.3)
    mid = _study(s, 2, a, "CT", days=30, device_id=dev.id, total_dlp=420.0)
    last = _study(s, 3, a, "XA", days=60, total_dap=12.0, total_rp_dose=0.4)
    _study(s, 4, b, "CT", days=31)
    out = data.patient_studies(s, mid.id)
    assert [r["id"] for r in out["rows"]] == [last.id, mid.id, first.id]
    assert [r["current"] for r in out["rows"]] == [False, True, False]
    assert out["total"] == 3 and out["pseudo_id"] == "P-AAAAA-00001"
    assert out["rows"][1]["dlp_total"] == 420.0 and out["rows"][1]["device_name"] != "—"
    body = repr(out)
    assert "TEST^A" not in body and "A-1" not in body and "1970" not in body


def test_window_keeps_the_current_study(session):
    s = session
    a = Patient(patient_id="A-2", pseudo_id="P-AAAAA-00002")
    s.add(a)
    s.flush()
    studies = [_study(s, 10 + i, a, days=i) for i in range(9)]
    undated = _study(s, 30, a, days=None)
    out = data.patient_studies(s, studies[0].id, around=2)
    assert [r["id"] for r in out["rows"]] == [studies[2].id, studies[1].id, studies[0].id, undated.id]
    assert out["total"] == 10
    out = data.patient_studies(s, studies[5].id, around=2)
    assert [r["id"] for r in out["rows"]] == [x.id for x in reversed(studies[3:8])]


def test_no_patient_and_unknown_study(session):
    st = _study(session, 50, None)
    assert data.patient_studies(session, st.id) == {"rows": [], "total": 0, "pseudo_id": None}
    assert data.patient_studies(session, 999) is None
