"""Readers' visual grading of images (imagequality/grading.py, api/routes/grading.py)."""

from __future__ import annotations

import os
import random
import time

import pytest
from sqlalchemy import select

from dozimetrix.imagequality import cache as iqcache
from dozimetrix.imagequality import grading

np = pytest.importorskip("numpy")
from tests.test_imagequality import SECRET, _import, phantom  # noqa: E402


def test_a_held_image_outlives_the_day_and_its_hold_ends(tmp_path):
    c = iqcache.ImageCache(tmp_path / "ic")
    for sop in ("1.1", "1.2"):
        c.put_bytes(b"x", "9", sop, ".dcm")
    c.hold("9", "1.1")
    two_days = time.time() - 2 * 86400
    for p in (c.path("9", "1.1"), c.path("9", "1.2")):
        os.utime(p, (two_days, two_days))
    assert c.prune() == 1 and c.has("9", "1.1") and not c.has("9", "1.2")
    old = time.time() - 15 * 86400
    os.utime(c.path("9", "1.1", ".hold"), (old, old))
    assert c.prune() == 2 and not (tmp_path / "ic").joinpath(iqcache.safe_name("9")).exists()


def test_pick_draws_level_by_level():
    cands = [(i, 5) for i in range(100)] + [(1000, 1)]
    rng = random.Random(3)
    picks = [grading.pick(cands, rng) for _ in range(400)]
    assert 120 < picks.count(1000) < 280  # the lone poor image about half the time, not 1 %
    assert grading.pick([], rng) is None


@pytest.fixture
def graded_app(tmp_path):
    from fastapi.testclient import TestClient

    from dozimetrix.api.app import create_app
    from dozimetrix.config import Settings
    from dozimetrix.db.migrate import upgrade
    from dozimetrix.db.models import Device, ImageQuality, Study, User
    from dozimetrix.db.session import make_engine, make_sessionmaker
    from dozimetrix.imagequality import runner
    from dozimetrix.security import hash_password

    url = f"sqlite:///{tmp_path / 'g.sqlite3'}"
    upgrade(url)
    engine = make_engine(url)
    c = iqcache.ImageCache(tmp_path / "imagecache")
    study_uid = "1.2.3.900"
    with make_sessionmaker(engine)() as s:
        s.add_all([User(username=u, password_hash=hash_password(f"{u}-pass-123"), roles=r)
                   for u, r in (("v", "viewer"), ("p", "viewer,pid"), ("r", "viewer,reader"),
                                ("r2", "reader"))])
        from dozimetrix.seeds.loader import load_all

        load_all(s)
        for i in range(4):
            ds = phantom(study_uid=study_uid, sop=f"{study_uid}.{i + 1}", seed=i, size=256)
            _import(s, ds)
            if i == 0:
                for d in s.scalars(select(Device).where(Device.station_name == "ROOM1")):
                    d.image_quality = True
            c.put_dataset(ds, study_uid, ds.SOPInstanceUID)
        st = s.scalar(select(Study).where(Study.study_uid == study_uid))
        runner.process(s, st.id, c, Settings(data_dir=tmp_path))
        s.commit()
        ids = s.scalars(select(ImageQuality.id).order_by(ImageQuality.id)).all()
        sid = st.id
    client = TestClient(create_app(Settings(database_url=url, data_dir=tmp_path), engine=engine,
                                   secret=SECRET))

    def login(u):
        client.cookies.clear()
        assert client.post("/api/login", json={"username": u,
                                                "password": f"{u}-pass-123"}).status_code == 200
    return client, login, make_sessionmaker(engine), ids, sid, c, study_uid


def test_only_readers_grade_and_readers_or_pid_open_the_image(graded_app):
    from dozimetrix.db.models import AuditLog

    client, login, maker, ids, sid, cache, study_uid = graded_app
    login("v")
    assert client.get("/api/grading/next").status_code == 403
    assert client.get(f"/api/grading/images/{ids[0]}/pixels").status_code == 403
    assert client.put(f"/api/grading/images/{ids[0]}/grade",
                      json={"grade": 4, "source": "queue"}).status_code == 403
    assert client.get(f"/api/studies/{sid}/image-quality/{ids[0]}/preview.png").status_code == 403
    login("p")
    assert client.get("/api/grading/next").status_code == 403
    r = client.get(f"/api/grading/images/{ids[0]}/pixels")
    assert r.status_code == 200 and int(r.headers["X-Rows"]) == 256
    assert len(r.content) == 256 * 256 * 2
    login("r")
    r = client.get(f"/api/grading/images/{ids[1]}/pixels")
    assert r.status_code == 200 and cache.path(study_uid, f"{study_uid}.2", ".hold").is_file()
    with maker() as s:
        assert s.scalar(select(AuditLog.username).where(AuditLog.action == "iq.image",
                                                        AuditLog.target == f"iq:{ids[1]}")) == "r"


def test_the_queue_is_blind_and_skips_what_the_reader_graded(graded_app):
    client, login, maker, ids, sid, cache, study_uid = graded_app
    login("r")
    body = client.get("/api/grading/next").json()
    item = body["item"]
    assert item["id"] in ids and body["left"] == 4
    assert set(item) == {"id", "exam", "room", "protocol", "anatomy", "projection",
                         "laterality", "size"}  # no level, score, DI, study or patient
    seen = set()
    for _ in range(4):
        item = client.get("/api/grading/next", params={"skip": ",".join(map(str, seen))}).json()["item"]
        seen.add(item["id"])
        assert client.put(f"/api/grading/images/{item['id']}/grade",
                          json={"grade": 4, "defects": ["noise", "bogus"],
                                "source": "queue", "seconds": 12}).status_code == 200
    assert seen == set(ids)
    body = client.get("/api/grading/next").json()
    assert body["item"] is None and body["done"]["queue"] == 4
    login("r2")  # another reader still has all of them, but not one they saw unblinded
    assert client.get("/api/grading/next").json()["left"] == 4
    assert client.put(f"/api/grading/images/{ids[0]}/grade",
                      json={"grade": 3, "source": "study"}).status_code == 200
    assert client.get("/api/grading/next").json()["left"] == 3


def test_a_second_grade_replaces_the_first_and_the_study_shows_both_sources(graded_app):
    from dozimetrix.db.models import ImageGrade

    client, login, maker, ids, sid, cache, study_uid = graded_app
    login("r")
    for g in (2, 5):
        assert client.put(f"/api/grading/images/{ids[0]}/grade",
                          json={"grade": g, "defects": ["motion"], "source": "queue"}).status_code == 200
    assert client.put(f"/api/grading/images/{ids[0]}/grade",
                      json={"grade": 3, "source": "study"}).status_code == 200
    assert client.put(f"/api/grading/images/{ids[0]}/grade",
                      json={"grade": 7, "source": "queue"}).status_code == 400
    with maker() as s:
        rows = s.scalars(select(ImageGrade).order_by(ImageGrade.id)).all()
        assert sorted((r.grade, r.criteria["source"]) for r in rows) == [(3, "study"), (5, "queue")]
        assert next(r for r in rows if r.grade == 5).criteria["defects"] == ["motion"]
    im = next(i for i in client.get(f"/api/studies/{sid}").json()["image_quality"]["images"]
              if i["id"] == ids[0])
    g = im["grades"]
    assert g["queue"] == {"n": 1, "mean": 5.0} and g["study"] == {"n": 1, "mean": 3.0}
    assert g["mine"]["queue"]["grade"] == 5 and "sop" not in im
    login("v")
    im = client.get(f"/api/studies/{sid}").json()["image_quality"]["images"][0]
    assert im["grades"]["mine"] == {} and im["preview"] is False


def test_a_not_gradeable_image_leaves_the_baselines(graded_app):
    from dozimetrix.db.models import ImageQuality
    from dozimetrix.imagequality import score

    client, login, maker, ids, sid, cache, study_uid = graded_app
    with maker() as s:
        key = s.get(ImageQuality, ids[0]).baseline_key
        assert len(score.history(s, key)) == 4
    login("r")
    assert client.put(f"/api/grading/images/{ids[0]}/grade",
                      json={"grade": 0, "defects": ["noise"], "source": "queue"}).status_code == 200
    with maker() as s:
        assert ids[0] not in {r.id for r in score.history(s, key)}
    assert client.put(f"/api/grading/images/{ids[0]}/grade",
                      json={"grade": 3, "source": "queue"}).status_code == 200  # undone
    with maker() as s:
        assert len(score.history(s, key)) == 4
