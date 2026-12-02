"""ct-regroup --apply: header-only CT studies stored before reconstructions were recognised."""

import datetime as dt

import pytest
from sqlalchemy import select

from dozimetrix import regroup
from dozimetrix.db.models import Alert, AlertRule, Event, Study
from dozimetrix.ingest.parse import parse
from dozimetrix.ingest.store import Store
from dozimetrix.net import qr
from tests import dicom_factory as f
from tests.test_qr import FakePACS


@pytest.fixture
def env(tmp_path):
    from dozimetrix.db.migrate import upgrade
    from dozimetrix.db.session import make_engine, make_sessionmaker

    url = f"sqlite:///{tmp_path / 'rg.sqlite3'}"
    upgrade(url)
    return (make_sessionmaker(make_engine(url)),)


STUDY = "7.1"
DAY = dt.date(2026, 1, 5)
SERIES = [("7.1.2", "H32s", 5.0), ("7.1.3", "H31s", 3.0), ("7.1.4", "H90s", 1.5)]
IDENTITY = ("irradiation_event_uids", "frame_of_reference_uid", "acquisition_number",
            "data_collection_diameter_mm", "z_range", "acquisition_time_range",
            "reconstructions")


def images(series_list=SERIES):
    """Three reconstructions of one spiral, 3 images each, tube current modulated."""
    out = []
    for series, kernel, thick in series_list:
        for i, (z, ctdi, t) in enumerate([(-600.0, 100.0, "100000"), (-460.0, 50.0, "100020"),
                                          (-320.0, 15.0, "100040")]):
            ds = f.ct_series_image(study_uid=STUDY, sop_uid=f"{series}.{i}", series_uid=series,
                                   ctdivol=ctdi, count=None, spacing=thick, pitch=0.55)
            ds.StudyDate = ds.AcquisitionDate = DAY.strftime("%Y%m%d")
            ds.StudyTime = "100000"
            ds.KVP, ds.TotalCollimationWidth, ds.DataCollectionDiameter = 130, 19.2, 500.0
            ds.ConvolutionKernel, ds.FrameOfReferenceUID, ds.AcquisitionNumber = kernel, "7.1.9", 2
            ds.AcquisitionTime, ds.InstanceNumber = t, i + 1
            ds.ImagePositionPatient = [0, 0, z]
            out.append(ds)
    return out


def store_the_old_way(maker, imgs):
    """As versions before the regrouping stored them: one event per series, no identity."""
    from dozimetrix.ingest.parse import mark_series_instances, mark_series_last

    with maker() as s:
        store = Store(s, b"q" * 32)
        for ds in imgs:
            if not str(ds.SOPInstanceUID).endswith(".0"):
                continue
            mark_series_instances(ds, 3)
            mark_series_last(ds, -320.0)
            p = parse(ds)
            for k in IDENTITY:
                p.events[0]["extra_json"].pop(k, None)
            store.store(p)
        s.commit()


def run(maker, pacs, tmp_path, **kw):
    node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
    return regroup.apply(maker, node, DAY, DAY + dt.timedelta(days=1),
                         tmp_path / "backup.jsonl", progress=lambda _m: None, **kw)


def header_events(maker):
    with maker() as s:
        st = s.scalar(select(Study).filter_by(study_uid=STUDY))
        return st, list(s.scalars(select(Event).where(Event.study_id == st.id)))


def test_reconstructions_stored_apart_become_one_event(env, tmp_path):
    maker, *_ = env
    imgs = images()
    store_the_old_way(maker, imgs)
    st, evs = header_events(maker)
    assert len(evs) == 3
    old_dlp = st.total_dlp
    pacs = FakePACS(imgs)
    try:
        summary = run(maker, pacs, tmp_path)
    finally:
        pacs.stop()
    st, evs = header_events(maker)
    assert len(evs) == 1 and len(evs[0].extra_json["reconstructions"]) == 3
    assert st.total_dlp < old_dlp / 2  # was counted three times, from the first image only
    assert (tmp_path / "backup.jsonl").read_text().count('"event_uid"') == 3
    assert not summary.rows[0].error


def test_a_second_run_changes_nothing(env, tmp_path):
    maker, *_ = env
    imgs = images()
    store_the_old_way(maker, imgs)
    pacs = FakePACS(imgs)
    try:
        run(maker, pacs, tmp_path)
        _, first = header_events(maker)
        again = run(maker, pacs, tmp_path)
    finally:
        pacs.stop()
    _, second = header_events(maker)
    assert not again.rows and [e.id for e in first] == [e.id for e in second]


def test_a_series_the_pacs_does_not_return_leaves_the_study_alone(env, tmp_path):
    maker, *_ = env
    imgs = images()
    store_the_old_way(maker, imgs)
    _, before = header_events(maker)
    pacs = FakePACS([d for d in imgs if not str(d.SeriesInstanceUID).endswith(".4")])
    try:
        summary = run(maker, pacs, tmp_path)
    finally:
        pacs.stop()
    _, after = header_events(maker)
    assert [e.id for e in after] == [e.id for e in before]
    assert "not read again" in summary.rows[0].error


def test_a_study_whose_dose_report_arrived_is_not_touched(env, tmp_path):
    maker, *_ = env
    imgs = images()
    store_the_old_way(maker, imgs)
    with maker() as s:
        s.scalar(select(Study).filter_by(study_uid=STUDY)).source_kind = "ct_rdsr"
        s.commit()
    pacs = FakePACS(imgs)
    try:
        summary = run(maker, pacs, tmp_path)
    finally:
        pacs.stop()
    _, evs = header_events(maker)
    assert len(evs) == 3 and not summary.rows  # no longer a suspect


def test_recent_studies_are_left_to_the_qr_run(env, tmp_path):
    maker, *_ = env
    node = qr.Node("127.0.0.1", 1, "X", "Y", timeout=1)
    today = dt.date.today()
    summary = regroup.apply(maker, node, today, today, tmp_path / "b.jsonl",
                            progress=lambda _m: None)
    assert not summary.rows


def test_an_alert_the_corrected_dose_no_longer_raises_is_acknowledged(env, tmp_path):
    maker, *_ = env
    imgs = images()
    store_the_old_way(maker, imgs)
    with maker() as s:
        st = s.scalar(select(Study).filter_by(study_uid=STUDY))
        rule = AlertRule(key="dlp-high", name="DLP", kind="threshold", metric="dlp_total",
                         threshold=st.total_dlp * 0.9, unit="mGy.cm", severity="warn",
                         enabled=True)
        s.add(rule)
        s.flush()
        s.add(Alert(rule_id=rule.id, study_id=st.id, study_datetime=st.study_datetime,
                    severity="warn", value=st.total_dlp, message="DLP high", status="open"))
        s.commit()
    pacs = FakePACS(imgs)
    try:
        run(maker, pacs, tmp_path)
    finally:
        pacs.stop()
    with maker() as s:
        (a,) = s.scalars(select(Alert)).all()
        assert a.status == "acknowledged" and a.ack_by == regroup.REPAIRER
        assert "counted once" in a.ack_note


# --- edge cases of one study's read and the summary --------------------------------------

def _bare_row(**kw):
    return regroup.Row(1, "u", None, "2026-01-05 08:00", None, **{
        "stored_events": 2, "stored_dlp": 100.0, **kw})


def test_a_hung_study_is_given_up_after_the_deadline(monkeypatch):
    import signal
    import time

    monkeypatch.setattr(regroup, "STUDY_DEADLINE_S", 1)
    monkeypatch.setattr(regroup, "read_headers", lambda node, uid: time.sleep(5))
    before = signal.getsignal(signal.SIGALRM)
    row = _bare_row()
    t0 = time.monotonic()
    regroup._read(None, row)
    assert time.monotonic() - t0 < 3 and row.error.startswith("TimeoutError")
    assert signal.getsignal(signal.SIGALRM) is before and signal.alarm(0) == 0


def test_a_failed_or_empty_read_is_an_error_row(monkeypatch):
    def boom(node, uid):
        raise ConnectionError("x" * 400)
    monkeypatch.setattr(regroup, "read_headers", boom)
    row = _bare_row()
    regroup._read(None, row)
    assert row.error.startswith("ConnectionError") and len(row.error) == 200
    monkeypatch.setattr(regroup, "read_headers", lambda node, uid: [])
    row = _bare_row()
    regroup._read(None, row)
    assert row.error == "no CT header read" and row.new_dlp is None


def test_localizers_count_in_dlp_but_not_as_events(monkeypatch):
    monkeypatch.setattr(regroup, "read_headers", lambda node, uid: [
        {"event_type": "localizer", "dlp": 1.0},
        {"event_type": "helical", "dlp": 50.0,
         "extra_json": {"reconstructions": [1, 2], "irradiation_event_uids": ["a"]}},
        {"event_type": "helical", "dlp": None}])
    row = _bare_row()
    regroup._read(None, row)
    assert (row.new_events, row.new_dlp, row.grouped) == (2, 51.0, "2 recons (IEU)")


def test_change_and_summary_with_no_stored_dlp():
    assert _bare_row(stored_dlp=0.0, new_dlp=10.0).change is None
    assert _bare_row(stored_dlp=None, new_dlp=10.0).change is None
    assert _bare_row(new_dlp=50.0).change == pytest.approx(-0.5)
    s = regroup.Summary([_bare_row(stored_dlp=0.0, new_dlp=0.0, new_events=1),
                         _bare_row(error="boom")])
    assert s.line() == ("2 studies, 1 read, 1 failed; 1 would lose events; "
                        "DLP 0 -> 0 mGy.cm")
    assert regroup.Summary().line().startswith("0 studies, 0 read, 0 failed")


def test_validate_reports_a_study_whose_report_has_no_dlp(env, monkeypatch):
    (maker,) = env
    with maker() as s:
        s.add(Study(study_uid="v.1", modality="CT", source_kind="ct_rdsr", total_dlp=0.0,
                    study_datetime=dt.datetime.combine(DAY, dt.time(9))))
        s.commit()
    monkeypatch.setattr(regroup, "read_headers",
                        lambda node, uid: [{"event_type": "helical", "dlp": 10.0}])
    lines = []
    out = regroup.validate(maker, None, DAY, DAY, 10, progress=lines.append)
    assert len(out.rows) == 1 and "headers 10 (no report DLP), 1 vs 0 events" in lines[0]


def test_dry_run_reads_the_real_pacs_and_changes_nothing(env):
    """``_read`` with the real ``read_headers`` (the unit tests above replace it): what a dry
    run reports is what ``apply`` would write."""
    maker, *_ = env
    imgs = images()
    store_the_old_way(maker, imgs)
    st, before = header_events(maker)
    pacs = FakePACS(imgs)
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        out = regroup.dry_run(maker, node, DAY, DAY + dt.timedelta(days=1),
                              progress=lambda _m: None)
    finally:
        pacs.stop()
    (row,) = out.rows
    assert not row.error and (row.stored_events, row.new_events) == (3, 1)
    assert row.grouped == "3 recons (fingerprint)" and row.new_dlp < st.total_dlp / 2
    _, after = header_events(maker)
    assert [e.id for e in after] == [e.id for e in before]  # a dry run writes nothing


def test_a_read_off_the_main_thread_runs_without_the_deadline(monkeypatch, caplog):
    import threading

    monkeypatch.setattr(regroup, "read_headers", lambda node, uid: [{"event_type": "helical",
                                                                     "dlp": 5.0}])
    row = _bare_row()
    t = threading.Thread(target=regroup._read, args=(None, row))
    t.start()
    t.join(10)
    assert not row.error and row.new_dlp == 5.0  # SIGALRM cannot be set here: no ValueError
    assert "no per-study deadline" in caplog.text
