"""The dose and quality summary SR: what the study page says, as text a PACS viewer shows."""

import datetime as dt
import io

import pydicom

from dozimetrix.api import data
from dozimetrix.db.models import HisLookup, SizeSource, Study, StudyRequest
from dozimetrix.export import summary_sr
from dozimetrix.ingest.parse import parse
from dozimetrix.ingest.store import Store
from dozimetrix.seeds.loader import load_all
from tests import dicom_factory as f

SECRET = b"s" * 32
T = summary_sr.T["ro"]  # the suite runs with the Romanian pack (its language: ro)
SRC = summary_sr.SOURCES["ro"]


def _store(session, ds):
    load_all(session)
    r = Store(session, SECRET).store(parse(ds))
    return session.get(Study, r.study_id)


def _order(session, st, score, indication="cough"):
    session.add(HisLookup(study_id=st.id, status="matched", attempts=1, request_id="R1",
                          match_score=score))
    session.add(StudyRequest(study_id=st.id, request_id="R1", ward="PEDIATRICS",
                             authored_on=dt.datetime(2025, 11, 6, 9), indication=indication))
    session.flush()


def _lines(session, st, tmp_path):
    ds = summary_sr.build(session, st, data.study_page(session, st.id, tmp_path))
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)  # a valid Part 10 file
    buf.seek(0)
    back = pydicom.dcmread(buf)
    assert back.SOPClassUID == summary_sr.BASIC_TEXT_SR
    return back, summary_sr.lines(back)


def test_dx_summary_has_dose_size_and_a_sure_order(session, tmp_path):
    st = _store(session, f.dx_image(study_uid="7.1", sop_uid="7.1.1"))
    st.weight_kg, st.weight_source = 21.0, SizeSource.chart_same_day
    _order(session, st, 0.95)
    back, lines = _lines(session, st, tmp_path)
    text = "\n".join(lines)
    assert back.StudyInstanceUID == "7.1" and back.SeriesNumber == 9900
    assert str(back.SoftwareVersions).startswith("Dozimetrix")
    assert T["dap"] in text and "#1" in text
    assert f"21 kg — {SRC[SizeSource.chart_same_day]}" in text
    assert f"{T['order']}: R1" in text and f"{T['indication']}: cough" in text
    assert T["matched"].format(s="0.95") in text


def test_weak_order_is_named_not_shown(session, tmp_path):
    st = _store(session, f.dx_image(study_uid="7.2", sop_uid="7.2.1"))
    _order(session, st, 0.37, indication="someone else's indication")
    _back, lines = _lines(session, st, tmp_path)
    text = "\n".join(lines)
    assert T["weak"].format(s="0.37") in text
    assert "someone else's indication" not in text and "R1" not in text


def test_estimated_weight_says_so_and_our_sr_is_not_read_back(session, tmp_path):
    st = _store(session, f.dx_image(study_uid="7.3", sop_uid="7.3.1"))
    st.weight_kg, st.weight_source = 25.0, SizeSource.estimated_reference
    back, lines = _lines(session, st, tmp_path)
    assert any(SRC[SizeSource.estimated_reference] in x for x in lines)
    assert parse(back).kind == "ignored"


def test_ct_series_against_its_drl(session, tmp_path):
    st = _store(session, f.ct_rdsr(study_uid="7.4", sop_uid="7.4.1"))
    _back, lines = _lines(session, st, tmp_path)
    text = "\n".join(lines)
    assert T["dlp"] in text and "CTDIvol" in text
    assert not any("Constant Angle" in x for x in lines)
