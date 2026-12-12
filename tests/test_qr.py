"""Query/retrieve against a fake PACS (pynetdicom C-FIND + C-GET SCP) with synthetic data."""

import datetime as dt
import socket

import pytest
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian
from pynetdicom import AE, evt
from pynetdicom.sop_class import (
    StudyRootQueryRetrieveInformationModelFind as FIND,
)
from pynetdicom.sop_class import (
    StudyRootQueryRetrieveInformationModelGet as GET,
)
from pynetdicom.sop_class import (
    StudyRootQueryRetrieveInformationModelMove as MOVE,
)
from sqlalchemy import select

from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import Study
from dozimetrix.db.session import make_engine, make_sessionmaker
from dozimetrix.ingest.parse import parse as parse_object
from dozimetrix.net import qr
from dozimetrix.net.spool import Spool, SpoolWorker
from tests import dicom_factory as f

DAY = dt.date(2025, 11, 6)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _with_meta(ds):
    m = FileMetaDataset()
    m.TransferSyntaxUID = ExplicitVRLittleEndian
    m.MediaStorageSOPClassUID, m.MediaStorageSOPInstanceUID = ds.SOPClassUID, ds.SOPInstanceUID
    ds.file_meta = m
    return ds


class FakePACS:
    """Holds objects grouped as study -> series -> instances."""

    def __init__(self, objects, cap=None, move_to=None):
        self.objects = [_with_meta(o) for o in objects]
        self.gets: list[str] = []
        self.finds: list[tuple] = []
        self.cap, self.move_to = cap, move_to  # move_to: {aet: (host, port)}
        self.counted = False  # give NumberOfStudyRelatedInstances
        self.ae = AE(ae_title="FAKEPACS")
        self.ae.add_supported_context(FIND)
        self.ae.add_supported_context(GET)
        self.ae.add_supported_context(MOVE)
        for uid in qr.SR_CLASSES + qr.IMAGE_CLASSES:
            self.ae.add_requested_context(uid, ExplicitVRLittleEndian)
        for uid in qr.SR_CLASSES + qr.IMAGE_CLASSES:
            self.ae.add_supported_context(uid, ExplicitVRLittleEndian, scu_role=True,
                                          scp_role=True)
        self.port = _free_port()
        self.server = self.ae.start_server(
            ("127.0.0.1", self.port), block=False,
            evt_handlers=[(evt.EVT_C_FIND, self.on_find), (evt.EVT_C_GET, self.on_get),
                          (evt.EVT_C_MOVE, self.on_move)])

    def on_find(self, event):
        q = event.identifier
        if q.QueryRetrieveLevel == "STUDY":
            want = str(q.get("ModalitiesInStudy", "") or "")
            t = str(q.get("StudyTime", "") or "")
            lo, hi = (t.split("-") + ["235959"])[:2] if t else ("000000", "235959")
            self.finds.append((want, t))
            studies = {}
            for o in self.objects:
                if o.StudyDate != q.StudyDate or not (lo <= o.StudyTime <= hi):
                    continue
                studies.setdefault(o.StudyInstanceUID, set()).add(o.Modality)
            counts = {u: sum(o.StudyInstanceUID == u for o in self.objects) for u in studies}
            if want:
                studies = {u: m for u, m in studies.items() if want in m}
            for n, (uid, mods) in enumerate(studies.items()):
                if self.cap and n >= self.cap:
                    break
                r = Dataset()
                r.QueryRetrieveLevel = "STUDY"
                r.StudyInstanceUID = uid
                r.ModalitiesInStudy = sorted(mods)
                if self.counted:
                    r.NumberOfStudyRelatedInstances = counts[uid]
                yield 0xFF00, r
        elif q.QueryRetrieveLevel == "IMAGE":
            for o in self.objects:
                if o.SeriesInstanceUID == q.SeriesInstanceUID:
                    r = Dataset()
                    r.QueryRetrieveLevel = "IMAGE"
                    r.SOPInstanceUID = o.SOPInstanceUID
                    r.InstanceNumber = o.get("InstanceNumber", 1)
                    yield 0xFF00, r
        else:
            series = {}
            for o in self.objects:
                if o.StudyInstanceUID == q.StudyInstanceUID:
                    series.setdefault(o.SeriesInstanceUID, [o, 0])[1] += 1
            for uid, (o, n) in series.items():
                r = Dataset()
                r.QueryRetrieveLevel = "SERIES"
                r.StudyInstanceUID, r.SeriesInstanceUID = q.StudyInstanceUID, uid
                r.Modality, r.NumberOfSeriesRelatedInstances = o.Modality, n
                r.SeriesNumber = o.get("SeriesNumber", "")
                r.SeriesDescription = o.get("SeriesDescription", "")
                yield 0xFF00, r

    def on_get(self, event):
        q = event.identifier
        hits = [o for o in self.objects if o.SeriesInstanceUID == q.SeriesInstanceUID
                and (q.QueryRetrieveLevel != "IMAGE" or o.SOPInstanceUID == q.SOPInstanceUID)]
        self.gets.append(q.SeriesInstanceUID)
        yield len(hits)
        for o in hits:
            yield 0xFF00, o

    def on_move(self, event):
        q = event.identifier
        hits = [o for o in self.objects if o.SeriesInstanceUID == q.SeriesInstanceUID]
        dest = event.move_destination
        dest = dest.decode() if isinstance(dest, bytes) else str(dest)
        yield self.move_to[dest.strip()]
        yield len(hits)
        for o in hits:
            yield 0xFF00, o

    def stop(self):
        self.server.shutdown()


def _date(ds, d="20251106"):
    ds.StudyDate = d
    return ds


@pytest.fixture
def env(tmp_path):
    url = f"sqlite:///{tmp_path / 'qr.sqlite3'}"
    upgrade(url)
    maker = make_sessionmaker(make_engine(url))
    spool = Spool(tmp_path / "spool")
    worker = SpoolWorker(spool, maker, b"q" * 32)

    def drain():
        total = 0
        while n := worker.drain():
            total += n
        return total

    return maker, spool, worker, drain


def test_backfill_day(env):
    maker, spool, worker, drain = env
    ct_sr = _date(f.ct_rdsr(study_uid="5.1", sop_uid="5.1.1"))
    dx = _date(f.dx_image(study_uid="5.2", sop_uid="5.2.1"))
    rf_sr = _date(f.proj_rdsr(study_uid="5.3", sop_uid="5.3.1"))
    rf_img = _date(f.dx_image(study_uid="5.3", sop_uid="5.3.2"))  # covered by the RDSR
    us = _date(f.dx_image(study_uid="5.4", sop_uid="5.4.1"))
    us.Modality = "US"
    pacs = FakePACS([ct_sr, dx, rf_sr, rf_img, us])
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        stats = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats, pause=0, progress=lambda _m: None,
                   workers=3)
        c = stats.counts
        assert c["studies_done"] == 3  # the US study is never returned (per-modality query)
        assert c["studies_by_dose_report"] == 2 and c["studies_by_headers"] == 1
        assert "5.3.2.9" not in pacs.gets  # images of an RDSR-covered study not fetched
        with maker() as s:
            uids = {x.study_uid: x for x in s.scalars(select(Study))}
        assert set(uids) == {"5.1", "5.2", "5.3"}
        assert uids["5.1"].total_dlp == pytest.approx(822.5)
        assert uids["5.2"].total_dap == pytest.approx(0.05)

        # a second run skips what is already in the database
        stats2 = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats2, pause=0, progress=lambda _m: None)
        assert stats2.counts["skipped_known"] == 3 and not stats2.counts["studies_done"]
    finally:
        pacs.stop()


def test_dry_run_and_done_days(env):
    maker, spool, worker, drain = env
    pacs = FakePACS([_date(f.dx_image(study_uid="6.1", sop_uid="6.1.1"))])
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", timeout=10)
        stats = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats, dry_run=True, pause=0,
                   progress=lambda _m: None)
        assert stats.counts["would_retrieve"] == 1 and not pacs.gets
    finally:
        pacs.stop()
    with maker() as s:
        qr.mark_day_done(s, DAY)
        qr.mark_day_done(s, DAY)
        assert qr.done_days(s) == {"2025-11-06"}


def test_partial_modality_run_does_not_finish_the_day(tmp_path, monkeypatch):
    from dozimetrix import cli

    calls = []
    monkeypatch.setattr(qr, "run_day", lambda *a, **k: calls.append(a[6]))  # mods
    url = f"sqlite:///{tmp_path / 'p.sqlite3'}"
    upgrade(url)
    cfg = tmp_path / "dozimetrix.toml"
    cfg.write_text(f'[security]\nsecret_file = "{tmp_path / "secret"}"\n')
    base = ["--config", str(cfg), "qr", "--url", url, "--host", "h", "--aec", "P",
            "--from", "2025-11-06",
            "--to", "2025-11-06"]
    assert cli.main(base + ["--modalities", "CT"]) == 0
    assert cli.main(base) == 0  # still runs: the CT-only run did not finish the day
    assert calls == [{"CT"}, {"CT", "DX", "CR", "RF", "XA", "MG", "NM", "PT", "SR"}]
    with make_sessionmaker(make_engine(url))() as s:
        assert qr.done_days(s) == {"2025-11-06"}


def test_queries_one_modality_at_a_time_and_splits_capped_days(env):
    maker, spool, worker, drain = env
    objs = []
    for i, hh in enumerate(["08", "09", "10", "13", "15", "17"]):
        o = _date(f.dx_image(study_uid=f"7.{i}", sop_uid=f"7.{i}.1"))
        o.StudyTime = f"{hh}0000"
        objs.append(o)
    pacs = FakePACS(objs, cap=2)
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", timeout=10, max_results=2)
        hits = qr.find_studies(node, DAY, "DX")
        assert sorted(h.uid for h in hits) == [f"7.{i}" for i in range(6)]
        assert all(m == "DX" for m, _ in pacs.finds) and len(pacs.finds) > 1
        stats = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats, {"CT", "DX"}, pause=0,
                   progress=lambda _m: None)
        assert {m for m, _ in pacs.finds} == {"DX", "CT"}  # one query per modality
        assert stats.counts["studies_done"] == 6
    finally:
        pacs.stop()


def test_retrieve_with_c_move(env):
    from dozimetrix.net.scp import Receiver

    maker, spool, worker, drain = env
    rx_port = _free_port()
    receiver = Receiver(spool, "DOZIMETRIX", rx_port, "127.0.0.1")
    receiver.start()
    pacs = FakePACS([_date(f.ct_rdsr(study_uid="8.1", sop_uid="8.1.1"))],
                    move_to={"DOZIMETRIX": ("127.0.0.1", rx_port)})
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10,
                       retrieve="move")
        stats = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats, {"SR"}, pause=0,
                   progress=lambda _m: None)
        assert stats.counts["studies_by_dose_report"] == 1 and receiver.received == 1
        with maker() as s:
            assert s.scalar(select(Study).filter_by(study_uid="8.1")).n_events == 2
    finally:
        pacs.stop()
        receiver.stop()


def test_pet_ct_whose_images_came_first_gets_its_ct_dose_report(env):
    maker, spool, worker, drain = env
    pet = _date(f.pet_image(study_uid="5.9", sop_uid="5.9.1"))
    ct_sr = _date(f.ct_rdsr(study_uid="5.9", sop_uid="5.9.2"))
    from dozimetrix.ingest.parse import parse
    from dozimetrix.ingest.store import Store

    with maker() as s:  # the PET images were imported before the CT dose report existed
        Store(s, b"q" * 32).store(parse(pet))
        s.commit()
    with maker() as s:
        st = s.scalar(select(Study).filter_by(study_uid="5.9"))
        assert st.modality == "PT" and st.total_dlp is None
        assert qr.needs_ct_dose(s, "5.9")
    pacs = FakePACS([pet, ct_sr])
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        stats = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats, pause=0, progress=lambda _m: None)
        assert stats.counts["ct_dose_studies"] == 1 and stats.counts["sr_objects"] == 1
        with maker() as s:
            st = s.scalar(select(Study).filter_by(study_uid="5.9"))
            assert st.modality == "PT" and st.total_dlp == pytest.approx(822.5)
            assert not qr.needs_ct_dose(s, "5.9")
        stats2 = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats2, pause=0, progress=lambda _m: None)
        assert stats2.counts["skipped_known"] == 1
        stats3 = qr.QRStats()  # the backfill finds nothing left to do
        qr.ct_dose_backfill(node, DAY, spool, drain, maker, stats3, pause=0,
                            progress=lambda _m: None)
        assert not stats3.counts
    finally:
        pacs.stop()


def test_ct_without_a_dose_report_falls_back_to_one_image_per_series(env):
    maker, spool, worker, drain = env
    imgs = [f.ct_series_image(study_uid="6.9", sop_uid=f"6.9.{i}", series_uid="6.9.s1",
                              ctdivol=10.0, count=None, spacing=5.0) for i in range(3)]
    imgs.append(f.ct_series_image(study_uid="6.9", sop_uid="6.9.9", series_uid="6.9.s2",
                                  ctdivol=4.0, count=None, spacing=3.0))
    for i, o in enumerate(imgs):
        o.InstanceNumber = i + 1
        o.ImagePositionPatient = [0, 0, -5.0 * i]  # 5 mm apart
        _date(o)
    pacs = FakePACS(imgs)
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        stats = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats, pause=0, progress=lambda _m: None)
        assert stats.counts["ct_header_images"] == 2  # one image per series, not all four
        # + the images along the 3-image series (CTDIvol samples, the last one's z position)
        assert len(pacs.gets) == 4
        with maker() as s:
            st = s.scalar(select(Study).filter_by(study_uid="6.9"))
            assert st.source_kind == "ct_header" and st.n_events == 2
            # series 1 (10 mGy): z range 10 mm + 5 mm slice + 0.7 x 20 mm beam over-ranging
            # = 29 mm; series 2 (4 mGy): one image, 1 x 3 mm
            assert st.total_dlp == pytest.approx(10.0 * 2.9 + 4.0 * 0.3)
            assert qr.needs_ct_sr(s, "6.9")
        stats2 = qr.QRStats()  # known only by headers: looked at again for a dose report
        qr.run_day(node, DAY, spool, drain, maker, stats2, pause=0, progress=lambda _m: None)
        assert stats2.counts["ct_dose_studies"] == 1 and stats2.counts["no_sr_series"] == 1
        stats2b = qr.QRStats()  # the PACS has none: not asked again on every run ...
        qr.run_day(node, DAY, spool, drain, maker, stats2b, pause=0, progress=lambda _m: None)
        assert stats2b.counts["skipped_known"] == 1 and not stats2b.counts["ct_dose_studies"]
        with maker() as s:  # ... only after the recheck period
            st = s.scalar(select(Study).filter_by(study_uid="6.9"))
            st.ct_dose_checked_at = dt.datetime.now() - dt.timedelta(
                days=qr.CT_DOSE_RECHECK_DAYS + 1)
            s.commit()
            assert qr.needs_ct_sr(s, "6.9")
    finally:
        pacs.stop()
    sr = _date(f.ct_rdsr(study_uid="6.9", sop_uid="6.9.50"))
    pacs = FakePACS([*imgs, sr])
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        qr.run_day(node, DAY, spool, drain, maker, qr.QRStats(), pause=0,
                   progress=lambda _m: None)
        with maker() as s:
            st = s.scalar(select(Study).filter_by(study_uid="6.9"))
            assert st.source_kind == "ct_rdsr" and st.total_dlp == pytest.approx(822.5)
            assert not qr.needs_ct_sr(s, "6.9")
    finally:
        pacs.stop()


def test_a_day_with_undelivered_objects_is_not_complete():
    stats = qr.QRStats()
    stats.tally({"claimed": 3, "delivered": 3, "failed": 0})
    assert not stats.incomplete
    stats.tally({"claimed": 3, "delivered": 2, "failed": 0})  # the PACS announced more
    assert stats.incomplete and stats.counts["not_delivered"] == 1
    other = qr.QRStats()
    other.tally({"claimed": 2, "delivered": 2, "failed": 1})  # a failed sub-operation
    assert other.incomplete and other.counts["failed_suboperations"] == 1
    third = qr.QRStats()
    third.add("study_errors")
    assert third.incomplete


def test_old_header_estimates_are_improved_by_a_second_read(env):
    maker, spool, worker, drain = env
    imgs = [f.ct_series_image(study_uid="6.8", sop_uid=f"6.8.{i}", series_uid="6.8.s1",
                              ctdivol=10.0, count=None, spacing=5.0, acquisition="SEQUENCED",
                              pitch=None) for i in range(3)]
    for i, o in enumerate(imgs):
        o.InstanceNumber = i + 1
        o.ImagePositionPatient = [0, 0, -2.0 * i]  # 2 mm apart: the images overlap
        _date(o)
    pacs = FakePACS(imgs)
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        # the study as an older version stored it: count x thickness (3 x 5 mm = 15 mm)
        old = f.ct_series_image(study_uid="6.8", sop_uid="6.8.0", series_uid="6.8.s1",
                                ctdivol=10.0, count=3, spacing=5.0, acquisition="SEQUENCED",
                                pitch=None)
        _date(old)
        parsed = parse_object(old)
        parsed.events[0]["extra_json"].pop("dlp_method")
        with maker() as s:
            from dozimetrix.ingest.store import Store
            Store(s, b"x" * 32).store(parsed)
            s.commit()
        stats = qr.QRStats()
        qr.ct_header_backfill(node, DAY, spool, drain, maker, stats, pause=0,
                              progress=lambda _m: None)
        assert stats.counts["ct_header_studies"] == 1
        with maker() as s:
            st = s.scalar(select(Study).filter_by(study_uid="6.8"))
            assert st.n_events == 1 and st.total_dlp == pytest.approx(10.0 * 0.9)  # 4 + 5 mm
        stats2 = qr.QRStats()  # nothing left to improve
        qr.ct_header_backfill(node, DAY, spool, drain, maker, stats2, pause=0,
                              progress=lambda _m: None)
        assert not stats2.counts
    finally:
        pacs.stop()


@pytest.mark.parametrize("extra, why", [
    (["--from", "2025-11-07", "--to", "2025-11-06"], "is after --to"),
    (["--to", "2025-11-06"], "--to needs --from"),
    (["--days", "0"], "--days must be at least 1")])
def test_qr_rejects_empty_or_partial_ranges(tmp_path, monkeypatch, capsys, extra, why):
    """A range with no days would print "finished" and exit 0: a timer looks healthy."""
    from dozimetrix import cli

    calls = []
    monkeypatch.setattr(qr, "run_day", lambda *a, **k: calls.append(a))
    url = f"sqlite:///{tmp_path / 'p.sqlite3'}"
    upgrade(url)
    cfg = tmp_path / "dozimetrix.toml"
    cfg.write_text(f'[security]\nsecret_file = "{tmp_path / "secret"}"\n')
    rc = cli.main(["--config", str(cfg), "qr", "--url", url, "--host", "h", "--aec", "P",
                   *extra])
    assert rc == 2 and why in capsys.readouterr().out and not calls


@pytest.mark.parametrize("n, k, expected", [
    (1, 8, []), (2, 8, [1]), (3, 8, [1, 2]), (55, 8, [8, 15, 23, 31, 39, 46, 54]),
    (10, 1, [])])
def test_ctdivol_sample_images_spread_along_the_series(n, k, expected):
    sops = [f"s{i}" for i in range(n)]
    assert qr.sample_images(sops, k) == [f"s{i}" for i in expected]


def test_ctrl_c_finishes_the_retrieval_under_way_and_starts_no_more(env, monkeypatch):
    import threading

    maker, spool, worker, drain = env
    pacs = FakePACS([_date(f.dx_image(study_uid=f"8.{i}", sop_uid=f"8.{i}.1")) for i in (1, 2, 3)])
    started, release, finished = [], threading.Event(), []

    def fake_retrieve(node, h, spool, drain, session_factory, stats):
        started.append(h.uid)
        release.wait(5)
        finished.append(h.uid)

    class InterruptedPool(qr.ThreadPoolExecutor):
        def map(self, fn, items):  # Ctrl-C arrives while the first study is being retrieved
            futures = [self.submit(fn, x) for x in items]
            while not started:
                threading.Event().wait(0.01)
            threading.Timer(0.2, release.set).start()
            raise KeyboardInterrupt
            yield from futures

    monkeypatch.setattr(qr, "retrieve_study", fake_retrieve)
    monkeypatch.setattr(qr, "ThreadPoolExecutor", InterruptedPool)
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", timeout=10)
        with pytest.raises(KeyboardInterrupt) as e:
            qr.run_day(node, DAY, spool, drain, maker, qr.QRStats(), {"DX"}, pause=0,
                       progress=lambda _m: None, workers=1)
        assert not isinstance(e.value, qr.Abandoned)
        assert len(started) == 1 and finished == started  # waited for it; queued ones never ran
    finally:
        pacs.stop()


def test_ctrl_c_ends_qr_without_a_traceback_and_leaves_the_day_open(tmp_path, monkeypatch,
                                                                     capsys):
    from dozimetrix import cli

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(qr, "run_day", interrupted)
    url = f"sqlite:///{tmp_path / 'p.sqlite3'}"
    upgrade(url)
    cfg = tmp_path / "dozimetrix.toml"
    cfg.write_text(f'[security]\nsecret_file = "{tmp_path / "secret"}"\n')
    rc = cli.main(["--config", str(cfg), "qr", "--url", url, "--host", "h", "--aec", "P",
                   "--from", "2025-11-06", "--to", "2025-11-06"])
    assert rc == 130 and "interrupted at 2025-11-06" in capsys.readouterr().out
    with make_sessionmaker(make_engine(url))() as s:
        assert qr.done_days(s) == set()


# --- edge cases: windows that cannot be split, partial series, the backfills -----------

def test_a_capped_hour_that_cannot_be_split_warns(env):
    objs = []
    for i in range(3):  # three studies in the same minute: the hour stays capped
        o = _date(f.dx_image(study_uid=f"8.{i}", sop_uid=f"8.{i}.1"))
        o.StudyTime = "080000"
        objs.append(o)
    pacs = FakePACS(objs, cap=2)
    warned = []
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", timeout=10, max_results=2)
        hits = qr.find_studies(node, DAY, "DX", warn=warned.append)
    finally:
        pacs.stop()
    assert len(hits) == 2 and len(warned) == 1 and "PACS limit" in warned[0]


@pytest.mark.parametrize(("window", "parts"), [
    (("000000", "235959"), [("000000", "115959"), ("120000", "235959")]),
    (("080000", "090000"), None),  # exactly one hour: not split
    (("080000", "090001"), [("080000", "083000"), ("083001", "090001")]),
])
def test_split_window(window, parts):
    assert qr._split(window) == parts


class _Assoc:
    def release(self):
        pass


def test_images_without_a_number_go_last(monkeypatch):
    rows = []
    for sop, num in [("c", "3"), ("x", None), ("a", "1"), ("y", ""), ("b", "2"),
                     (None, "0")]:
        d = Dataset()
        if sop:
            d.SOPInstanceUID = sop
        if num is not None:
            d.InstanceNumber = num
        rows.append(d)
    monkeypatch.setattr(qr, "_assoc_find", lambda node: _Assoc())
    monkeypatch.setattr(qr, "_find", lambda assoc, q: rows)
    assert qr.series_images(None, "s", "se") == ["a", "b", "c", "x", "y"]
    rows = qr.series_image_numbers(None, "s", "se")
    assert qr.numbered(rows) == ["a", "b", "c"]  # sampling never ends on an unnumbered one
    assert qr.numbered([("x", None), ("y", None)]) == ["x", "y"]
    monkeypatch.setattr(qr, "_find", lambda assoc, q: [])
    assert qr.first_last_instance(None, "s", "se") == (None, None)


def _one_per_series(monkeypatch, sops, values):
    seen = {}
    monkeypatch.setattr(qr, "series_image_numbers",
                        lambda node, st, se: [(s, i) for i, s in enumerate(sops)])
    monkeypatch.setattr(qr, "image_values", values)

    def retrieve(node, st, series, spool, instances=None, counts=None, ends=None):
        seen.update(series=series, instances=instances, counts=counts, ends=ends)
        return {"claimed": 1, "delivered": 1}
    monkeypatch.setattr(qr, "retrieve", like(qr.retrieve, retrieve))
    stats = qr.QRStats()
    n = qr.one_per_series(None, "s", [{"uid": "se", "instances": len(sops)}], None, stats,
                          "k", with_counts=True)
    return n, seen, stats


def test_one_per_series_keeps_the_samples_without_the_last_image(monkeypatch):
    sops = [f"i{i}" for i in range(20)]
    n, seen, _ = _one_per_series(
        monkeypatch, sops, lambda node, st, se, picks: [{"z": 1, "ctdivol": 5}] * (len(picks) - 1))
    assert n == 1 and seen["ends"] == {"se": {"samples": [{"z": 1, "ctdivol": 5}] * 6}}
    assert seen["counts"] == {"se": 20} and seen["instances"] == {"se": "i0"}


def test_one_per_series_keeps_the_count_when_the_samples_fail(monkeypatch):
    def fail(*_a):
        raise TimeoutError("slow PACS")
    n, seen, _ = _one_per_series(monkeypatch, [f"i{i}" for i in range(20)], fail)
    assert n == 1 and seen["ends"] is None and seen["counts"] == {"se": 20}


def test_one_per_series_with_a_whole_series_records_its_end(monkeypatch):
    def values(node, st, se, picks):
        return [{"z": i, "ctdivol": 4.0} for i, _ in enumerate(picks)]
    _, seen, _ = _one_per_series(monkeypatch, [f"i{i}" for i in range(20)], values)
    end = seen["ends"]["se"]
    assert end["z"] == 6 and len(end["samples"]) == 7


def test_one_per_series_with_no_images_retrieves_nothing(monkeypatch):
    n, seen, _ = _one_per_series(monkeypatch, [], lambda *a: [])
    assert n == 0 and seen == {}


def _studies(maker, rows):
    from dozimetrix.db.models import Device

    with maker() as s:
        local = Device(station_name="CT1", manufacturer="TOSHIBA", is_local=True, identity_key="t1")
        s.add(local)
        s.flush()
        for uid, modality, kind, when, extra in rows:
            s.add(Study(study_uid=uid, modality=modality, source_kind=kind,
                        study_datetime=when, device_id=local.id, **extra))
        s.commit()


def test_backfills_take_the_day_only_and_survive_one_failure(env, monkeypatch):
    maker, spool, _worker, drain = env
    lo = dt.datetime.combine(DAY, dt.time())
    _studies(maker, [
        ("b.first", "CT", "ct_header", lo, {}),  # the day's first second
        ("b.last", "CT", "ct_header", lo + dt.timedelta(seconds=86399), {}),
        ("b.next", "CT", "ct_header", lo + dt.timedelta(days=1), {}),  # tomorrow
        ("b.prev", "CT", "ct_header", lo - dt.timedelta(seconds=1), {}),  # yesterday
        ("b.pet", "PT", "pet_image", lo + dt.timedelta(hours=3), {}),
    ])
    calls = []

    def fetch(node, uid, *_a, **_k):
        calls.append(uid)
        if uid == "b.first":
            raise ConnectionError("association aborted")
        return 1

    # the fakes take the real signatures: a call site that swaps spool and series fails here
    for name in ("fetch_dose_pages", "fetch_staff", "fetch_sr"):
        monkeypatch.setattr(qr, name, like(getattr(qr, name), fetch))
    monkeypatch.setattr(qr, "find_series", like(qr.find_series, lambda node, uid: []))
    quiet = {"pause": 0, "progress": lambda _m: None}

    stats = qr.QRStats()
    qr.dose_page_backfill(None, DAY, spool, drain, maker, stats, **quiet)
    assert sorted(calls) == ["b.first", "b.last"]
    assert stats.counts["study_errors"] == 1 and stats.counts["dose_page_studies"] == 1

    calls.clear()
    stats = qr.QRStats()
    qr.staff_backfill(None, DAY, spool, drain, maker, stats, **quiet)
    assert sorted(calls) == ["b.first", "b.last"] and stats.counts["staff_studies"] == 1

    calls.clear()
    stats = qr.QRStats()
    qr.ct_dose_backfill(None, DAY, spool, drain, maker, stats, **quiet)
    assert calls == ["b.pet"] and stats.counts["ct_dose_studies"] == 1


def like(real, fake):
    """``fake`` behind ``real``'s signature, with the arguments checked by type where the
    real ones are a spool, a callable or a list: a mismatched call raises TypeError."""
    import inspect

    sig = inspect.signature(real)

    def call(*a, **k):
        bound = sig.bind(*a, **k)
        for name, value in bound.arguments.items():
            kind = str(sig.parameters[name].annotation)
            if value is None:
                continue
            if kind.startswith("Spool") and not isinstance(value, qr.Spool):
                raise TypeError(f"{real.__name__}: {name} is not a Spool: {value!r}")
            if kind.startswith("Callable") and not callable(value):
                raise TypeError(f"{real.__name__}: {name} is not callable: {value!r}")
            if kind.startswith("list") and not isinstance(value, list):
                raise TypeError(f"{real.__name__}: {name} is not a list: {value!r}")
            if kind == "QRStats" and not isinstance(value, qr.QRStats):
                raise TypeError(f"{real.__name__}: {name} is not QRStats: {value!r}")
        return fake(*a, **k)
    return call


def test_dose_pages_only_from_short_ct_series(monkeypatch):
    got = {}

    def retrieve(node, st, series, spool, *_rest):
        got["series"] = series
        return {"claimed": 2, "delivered": 1}
    monkeypatch.setattr(qr, "retrieve", like(qr.retrieve, retrieve))
    drained = []
    series = [{"uid": "big", "modality": "CT", "instances": 300},
              {"uid": "page", "modality": "CT", "instances": qr.DOSE_PAGE_MAX_IMAGES},
              {"uid": "none", "modality": "CT", "instances": None},
              {"uid": "pt", "modality": "PT", "instances": 2}]
    stats = qr.QRStats()
    assert qr.fetch_dose_pages(None, "s", None, lambda: drained.append(1), stats, series) == 1
    assert got["series"] == ["page"] and drained and stats.counts["not_delivered"] == 1
    stats = qr.QRStats()
    assert qr.fetch_dose_pages(None, "s", None, lambda: 0, stats, series[:1]) == 0
    assert stats.counts["no_dose_page_series"] == 1


def test_samples_end_on_the_last_numbered_image(monkeypatch):
    seen = {}
    monkeypatch.setattr(qr, "series_image_numbers", lambda node, st, se: [
        *[(f"i{i}", i) for i in range(10)], ("extra", None)])

    def values(node, st, se, picks):
        seen["picks"] = picks
        return [{"z": float(i), "ctdivol": 3.0} for i, _ in enumerate(picks)]
    monkeypatch.setattr(qr, "image_values", values)
    monkeypatch.setattr(qr, "retrieve", like(
        qr.retrieve, lambda node, st, series, spool, instances=None, counts=None, ends=None:
        seen.setdefault("ends", ends) and {"claimed": 1, "delivered": 1}))
    qr.one_per_series(None, "s", [{"uid": "se", "instances": 11}], None, qr.QRStats(), "k",
                      with_counts=True)
    assert seen["picks"][-1] == "i9" and "z" in seen["ends"]["se"]


# ------------------------------------------------------------- a study still arriving

T0 = dt.datetime.combine(DAY, dt.time(12, 0))


def _ct_images(study, series, n, ctdivol=10.0):
    out = []
    for i in range(n):
        o = f.ct_series_image(study_uid=study, sop_uid=f"{series}.{i}", series_uid=series,
                              ctdivol=ctdivol, count=None, spacing=5.0)
        o.InstanceNumber = i + 1
        o.ImagePositionPatient = [0, 0, -5.0 * i]
        out.append(_date(o))
    return out


def _run(node, env, when, settle=None):
    maker, spool, worker, drain = env
    stats = qr.QRStats()
    qr.run_day(node, DAY, spool, drain, maker, stats, pause=0, progress=lambda _m: None,
               settle=settle, now=when)
    return stats


def test_a_ct_is_read_only_once_it_stops_arriving_and_again_when_its_report_comes(env):
    """The scanner sends its series over minutes and the dose report last: a study read on
    first sight would keep the dose of its first series only (accession 1805966)."""
    maker = env[0]
    pacs = FakePACS(_ct_images("9.1", "9.1.s1", 3))
    pacs.counted = True
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        st = _run(node, env, T0)  # first sight: may still be arriving
        assert st.counts["deferred"] == 1 and not pacs.gets and not st.incomplete
        pacs.objects += [_with_meta(o) for o in _ct_images("9.1", "9.1.s2", 2, 4.0)]
        st = _run(node, env, T0 + dt.timedelta(minutes=12))  # it grew: still arriving
        assert st.counts["deferred"] == 1 and not pacs.gets
        st = _run(node, env, T0 + dt.timedelta(minutes=35))  # still for 23 min: read it
        assert st.counts["studies_done"] == 1 and st.counts["ct_header_images"] == 2
        with maker() as s:
            study = s.scalar(select(Study).filter_by(study_uid="9.1"))
            assert study.source_kind == "ct_header" and study.n_events == 2
        # settled without a dose report: asked for one once (none yet), then a week's rest
        st = _run(node, env, T0 + dt.timedelta(minutes=50))
        assert st.counts["no_sr_series"] == 1 and not st.counts["studies_grown"]
        # the dose report arrives after we read the headers: read again, the report wins
        pacs.objects.append(_with_meta(_date(f.ct_rdsr(study_uid="9.1", sop_uid="9.1.50"))))
        st = _run(node, env, T0 + dt.timedelta(minutes=62))
        assert st.counts["studies_grown"] == 1 and st.counts["sr_objects"] == 1
        with maker() as s:
            study = s.scalar(select(Study).filter_by(study_uid="9.1"))
            assert study.source_kind == "ct_rdsr" and study.total_dlp == pytest.approx(822.5)
        st = _run(node, env, T0 + dt.timedelta(minutes=75))
        assert st.counts["skipped_known"] == 1 and not st.counts["studies_grown"]
    finally:
        pacs.stop()


def test_a_dose_report_ends_the_wait(env):
    pacs = FakePACS([*_ct_images("9.2", "9.2.s1", 2),
                     _date(f.ct_rdsr(study_uid="9.2", sop_uid="9.2.50"))])
    pacs.counted = True
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        st = _run(node, env, T0)
        assert not st.counts["deferred"] and st.counts["studies_by_dose_report"] == 1
    finally:
        pacs.stop()


def test_a_study_that_keeps_growing_is_read_after_max_hours(env):
    pacs = FakePACS(_ct_images("9.3", "9.3.s1", 1))
    pacs.counted = True
    settle = qr.Settle(minutes=20, max_hours=1)
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        for k in range(5):  # a new image every 12 min
            st = _run(node, env, T0 + dt.timedelta(minutes=12 * k), settle)
            assert st.counts["deferred"] == 1
            pacs.objects += [_with_meta(o) for o in _ct_images("9.3", f"9.3.s{k + 2}", 1)]
        st = _run(node, env, T0 + dt.timedelta(minutes=61), settle)
        assert st.counts["studies_done"] == 1 and not st.counts["deferred"]
    finally:
        pacs.stop()


def test_older_days_are_read_at_once(env):
    pacs = FakePACS(_ct_images("9.4", "9.4.s1", 1))
    pacs.counted = True
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        st = _run(node, env, T0 + dt.timedelta(days=3))
        assert st.counts["studies_done"] == 1 and not st.counts["deferred"]
    finally:
        pacs.stop()


def test_a_day_with_studies_still_arriving_is_not_done(tmp_path, monkeypatch):
    from dozimetrix import cli

    monkeypatch.setattr(qr, "run_day", lambda *a, **k: a[5].add("deferred"))  # stats
    url = f"sqlite:///{tmp_path / 'd.sqlite3'}"
    upgrade(url)
    cfg = tmp_path / "dozimetrix.toml"
    cfg.write_text(f'[security]\nsecret_file = "{tmp_path / "secret"}"\n')
    assert cli.main(["--config", str(cfg), "qr", "--url", url, "--host", "h", "--aec", "P",
                     "--from", "2025-11-06", "--to", "2025-11-06"]) == 0  # not a failure
    with make_sessionmaker(make_engine(url))() as s:
        assert qr.done_days(s) == set()


def test_our_own_sr_in_the_pacs_is_not_a_dose_report(env):
    """Our dose SR sent to the PACS: its series is left out, the study is still read from
    the image headers, and a device's own RDSR next to it is still used."""
    from dozimetrix.export import rdsr

    maker, spool, worker, drain = env
    dx = _date(f.dx_image(study_uid="9.1", sop_uid="9.1.1"))
    with maker() as s:  # our SR of the same study, as it would sit in the PACS
        from dozimetrix.ingest.store import Store

        st = s.get(Study, Store(s, b"q" * 32).store(parse_object(dx)).study_id)
        ours = rdsr.build(st, b"q" * 32, identified=True)
        s.rollback()
    ours.StudyDate = "20251106"
    rf_sr = _date(f.proj_rdsr(study_uid="9.2", sop_uid="9.2.1"))
    with maker() as s:
        st2 = s.get(Study, Store(s, b"q" * 32).store(parse_object(rf_sr)).study_id)
        ours2 = rdsr.build(st2, b"q" * 32, identified=True)
        s.rollback()
    ours2.StudyDate = "20251106"
    pacs = FakePACS([dx, ours, rf_sr, ours2])
    try:
        node = qr.Node("127.0.0.1", pacs.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
        stats = qr.QRStats()
        qr.run_day(node, DAY, spool, drain, maker, stats, pause=0, progress=lambda _m: None)
        assert ours.SeriesInstanceUID not in pacs.gets
        assert ours2.SeriesInstanceUID not in pacs.gets
        assert stats.counts["studies_by_headers"] == 1
        assert stats.counts["studies_by_dose_report"] == 1
        with maker() as s:
            got = {x.study_uid: x.source_kind for x in s.scalars(select(Study))}
        assert got == {"9.1": "header", "9.2": "proj_rdsr"}
    finally:
        pacs.stop()
