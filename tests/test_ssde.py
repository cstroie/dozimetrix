"""SSDE from Dw: published fits vs the reports' tables; event rules."""

import pytest

from dozimetrix import ssde
from dozimetrix.db.models import Event

# AAPM 204 Table 1D (32 cm) and Table 2D (16 cm): effective diameter -> f
TABLE_32 = {8: 2.76, 10: 2.57, 15: 2.14, 20: 1.78, 25: 1.48, 30: 1.23, 35: 1.02, 45: 0.71}
TABLE_16 = {6: 1.49, 10: 1.27, 15: 1.05, 20: 0.86, 25: 0.71, 30: 0.59, 45: 0.33}


@pytest.mark.parametrize(("phantom", "table"), [(32, TABLE_32), (16, TABLE_16)])
def test_body_fit_matches_the_report_tables(phantom, table):
    for d, f in table.items():
        assert ssde.factor(d, phantom, head=False)[0] == pytest.approx(f, abs=0.01)


def test_ranges_head_and_phantom_rules():
    assert ssde.factor(7.9, 32, head=False) is None  # below the tabulated 8 cm
    assert ssde.factor(46, 16, head=False) is None
    f, method = ssde.factor(15, 16, head=True)  # AAPM 293 Eq. 1
    assert f == pytest.approx(1.9852 * 2.718281828 ** (-0.0486 * 15)) and method == "aapm293_head16"
    assert ssde.factor(15, 32, head=True) is None  # head on the body phantom: no factor


def test_event():
    ev = Event(ctdivol=10.0, wed_mm=200, ct_phantom_cm=32, anatomy="Abdomen", is_localizer=False)
    val, method = ssde.for_event(ev, head=False)
    assert val == pytest.approx(17.8, abs=0.1) and method == "aapm204_body32"
    ev.ct_phantom_cm = 16
    assert ssde.for_event(ev, head=True)[1] == "aapm293_head16"
    ev.wed_mm = None
    assert ssde.for_event(ev, head=True) is None


@pytest.mark.parametrize("dw", [None, 0, -3])
def test_no_factor_without_a_positive_diameter(dw):
    assert ssde.factor(dw, 32, head=False) is None
    assert ssde.factor(dw, 16, head=True) is None


def test_body_factor_needs_a_known_phantom_and_keeps_the_range_ends():
    assert ssde.factor(20, 24, head=False) is None  # no published fit for a 24 cm phantom
    assert ssde.factor(8.0, 32, head=False)[1] == "aapm204_body32"  # the ends are inside
    assert ssde.factor(45.0, 32, head=False) is not None
    assert ssde.factor(45.01, 32, head=False) is None


def test_head_factor_only_for_a_plausible_head_diameter():
    assert ssde.factor(6, 16, head=True) is not None and ssde.factor(30, 16, head=True)
    assert ssde.factor(5.9, 16, head=True) is None
    assert ssde.factor(40, 16, head=True) is None  # a body Dw on a head series


@pytest.mark.parametrize("change", [
    {"is_localizer": True}, {"ctdivol": None}, {"wed_mm": 0}, {"ct_phantom_cm": None},
    {"wed_mm": 600},  # 60 cm: outside the body table
])
def test_event_without_ssde(change):
    ev = Event(ctdivol=10.0, wed_mm=200, ct_phantom_cm=32, is_localizer=False)
    for k, v in change.items():
        setattr(ev, k, v)
    assert ssde.for_event(ev, head=False) is None


def test_update_only_the_studies_named(session):
    import datetime as dt

    from sqlalchemy import select

    from dozimetrix.db.models import Study

    a, b = (Study(study_uid=f"9.9.{i}", modality="CT", source_kind="ct_rdsr", study_datetime=dt.datetime(2026, 1, 1))
            for i in (1, 2))
    session.add_all([a, b])
    session.flush()
    for st in (a, b):
        session.add(Event(study_id=st.id, ctdivol=10.0, wed_mm=200, ct_phantom_cm=32,
                          is_localizer=False, event_type="axial"))
    session.flush()
    assert ssde.update(session, study_ids=[a.id]) == 1
    calc = {e.study_id: e.ssde_calc for e in session.scalars(
        select(Event).where(Event.study_id.in_([a.id, b.id])))}
    assert calc[a.id] == pytest.approx(17.8, abs=0.1) and calc[b.id] is None
    assert ssde.update(session, study_ids=[a.id]) == 0  # unchanged: nothing counted
