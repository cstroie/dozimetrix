"""Dw estimated from the topogram: the row integral, refusals, series matching, storage."""

import math

import pytest

from dozimetrix import ssde, topogram
from dozimetrix.db.models import Event

from .dicom_factory import topogram as topo_ds

pytest.importorskip("numpy")
CAL = topogram.calibration("SIEMENS", "Emotion 16")


def cal_for_water(per_mm=1.0):
    """A calibration under which the synthetic cylinder's signal is its true area."""
    # signal per row = per_mm * area(mm²) / 1 ; area cm² = signal / (100 * per_mm)
    return topogram.Calibration("test_v1", CAL.manufacturer, CAL.model,
                                {130: 1 / (100 * per_mm), 110: 1 / (100 * per_mm)}, frozenset({25}))


def test_calibration_lookup():
    assert CAL is not None and CAL.name.startswith("emotion16_")
    assert topogram.calibration("SIEMENS", "SOMATOM Definition Edge") is None
    assert topogram.calibration("GE MEDICAL SYSTEMS", "Emotion 16") is None


def test_cylinder_gives_its_diameter():
    p = topogram.profile(topo_ds(radius_mm=100))
    dw, method = topogram.estimate(p, cal_for_water(), -150, -300)  # rows 150..300
    assert method == "test_v1"
    assert dw == pytest.approx(200, rel=0.02)


def test_view_independent_and_scaled():
    p = topogram.profile(topo_ds(radius_mm=60, per_mm=2.0))
    dw, _ = topogram.estimate(p, cal_for_water(per_mm=2.0), -150, -300)
    assert dw == pytest.approx(120, rel=0.03)


@pytest.mark.parametrize(("kw", "z", "anatomy", "reason"), [
    ({"rows": (200, 400)}, (-150, -300), None, "none:coverage"),  # scan starts above the topogram
    ({"ma": 120}, (-150, -300), None, "none:ma"),
    ({"kvp": 80}, (-150, -300), None, "none:kv"),
    ({}, (-150, -300), "Extremity", "none:anatomy"),
    ({"radius_mm": 240}, (-150, -300), None, "none:range"),  # 48 cm: implausible
])
def test_refusals(kw, z, anatomy, reason):
    p = topogram.profile(topo_ds(**kw))
    assert topogram.estimate(p, cal_for_water(), *z, anatomy) == (None, reason)


def test_unreadable_topogram():
    ds = topo_ds()
    ds.PixelData = bytes(512 * 512 * 2)
    assert topogram.profile(ds) == "empty"


def test_match_series_by_protocol():
    series = [{"modality": "CT", "description": "Topogram  0.6  T20f", "instances": 1, "uid": "t"},
              {"modality": "CT", "description": "TAP nativ  5.0  B41s", "instances": 113, "uid": "a"},
              {"modality": "CT", "description": "TAP nativ  1.5  B41s", "instances": 376, "uid": "b"},
              {"modality": "CT", "description": "TAP nativ  1.5  SPO  cor", "instances": 400, "uid": "c"},
              {"modality": "CT", "description": "TAP nativity  2.0  B41s", "instances": 999, "uid": "d"}]
    assert topogram.match_series("TAP nativ", series)["uid"] == "b"
    assert topogram.match_series("Neck", series) is None
    assert topogram.match_series(None, series) is None


def test_ssde_uses_topogram_only_without_a_reported_dw():
    ev = Event(ctdivol=10.0, wed_topo_mm=200, ct_phantom_cm=32, is_localizer=False)
    val, method = ssde.for_event(ev, head=False)
    assert val == pytest.approx(17.8, abs=0.1) and method == "aapm204_body32_topo"
    ev.wed_mm = 250
    assert ssde.for_event(ev, head=False)[1] == "aapm204_body32"


def test_estimate_left_out_of_aggregates():
    topo = Event(ssde=None, ssde_calc=17.8, ssde_method="aapm204_body32_topo")
    measured = Event(ssde=None, ssde_calc=17.8, ssde_method="aapm204_body32")
    reported = Event(ssde=12.0, ssde_calc=17.8, ssde_method="aapm204_body32_topo")
    assert ssde.aggregate(topo) is None
    assert ssde.aggregate(measured) == 17.8
    assert ssde.aggregate(reported) == 12.0
    assert ssde.estimated("aapm293_head16_topo") and not ssde.estimated(None)


def test_method_fits_the_column():
    longest = max(len(f"aapm204_body{p}") for p in (16, 32)) + len(ssde.TOPO)
    assert longest <= 24 and len("none:coverage") <= 24
    assert math.isclose(2 * math.sqrt(1 / math.pi), 1.128, rel_tol=1e-3)


def test_qr_wiring_stores_estimate_and_ssde(session, monkeypatch):
    """The QR step with a fake PACS: topogram + first/last axial image -> wed_topo_mm, SSDE."""
    import contextlib
    import datetime as dt
    from types import SimpleNamespace

    from sqlalchemy import select

    from dozimetrix.db.models import Device, Study
    from dozimetrix.net import qr

    dev = Device(manufacturer="SIEMENS", model_name="Emotion 16", identity_key="topo-test", is_local=True)
    session.add(dev)
    session.flush()
    st = Study(study_uid="9.9.1", modality="CT", device_id=dev.id, study_datetime=dt.datetime(2026, 1, 1),
               source_kind="ct_rdsr", n_events=2)
    st.events = [Event(protocol="Topogram", is_localizer=True, kvp=130),
                 Event(protocol="Abd nativ", is_localizer=False, ctdivol=5.0, ct_phantom_cm=32, anatomy="Abdomen")]
    session.add(st)
    session.flush()

    series = [{"modality": "CT", "description": "Topogram  0.6  T20f", "instances": 1, "uid": "T"},
              {"modality": "CT", "description": "Abd nativ  5.0  B41s", "instances": 60, "uid": "A"}]
    cyl = topo_ds(radius_mm=150, per_mm=1.0)  # 30 cm water cylinder, rows 100..400 = z -100..-400

    def axial(z):
        return SimpleNamespace(ImagePositionPatient=[0, 0, z], get=lambda k, d=None: [0, 0, z])

    monkeypatch.setattr(qr, "series_images", lambda n, s, uid: [uid + ".1"])
    monkeypatch.setattr(qr, "first_last_instance", lambda n, s, uid: (uid + ".1", uid + ".2"))
    monkeypatch.setattr(qr, "fetch_images", lambda n, s, uid, sops:
                        [cyl] if uid == "T" else [axial(-150.0), axial(-350.0)])
    monkeypatch.setattr("dozimetrix.config.load_settings", lambda: SimpleNamespace(topogram_dw=True))
    # the fitted k for 130 kV does not suit the synthetic counts: use a water calibration
    monkeypatch.setattr(topogram, "CALIBRATIONS", (cal_for_water(),))

    stats = qr.QRStats()
    qr.topogram_dw(None, "9.9.1", series, lambda: contextlib.nullcontext(session), stats)
    ev = session.scalar(select(Event).where(Event.study_id == st.id, Event.is_localizer.is_(False)))
    assert ev.wed_topo_method == "test_v1"
    assert ev.wed_topo_mm == pytest.approx(300, rel=0.02)
    assert ev.wed_mm is None  # never written: the RDSR export would call it measured
    assert ev.ssde_method == "aapm204_body32_topo" and ev.ssde_calc == pytest.approx(
        5.0 * 3.704369 * math.exp(-0.03671937 * 30), rel=0.03)
    # done once: a second run does nothing
    assert qr.topogram_events(session, "9.9.1") is None
