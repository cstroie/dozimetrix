"""A generic (no country) installation end to end: no Romanian data loaded, every page answers.

The database is set up as the wizard would set it: the generic pack chosen, the core seeds
loaded. Children and adults of every modality are classified; then every GET endpoint that
needs no path parameter is called, and a few that do."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from dozimetrix import alerts, classify, pack, refcache
from dozimetrix.api.app import create_app
from dozimetrix.config import Settings
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import (
    AppSetting,
    CodeSystem,
    Device,
    Event,
    GroupScheme,
    Patient,
    ReferenceSet,
    Study,
    User,
)
from dozimetrix.db.session import make_engine, make_sessionmaker
from dozimetrix.security import hash_password
from dozimetrix.seeds.loader import load_all

SECRET = b"g" * 32
NOW = dt.datetime(2026, 11, 21, 10, 0)


@pytest.fixture(scope="module")
def generic(tmp_path_factory):
    old = pack.fallback
    pack.fallback = "generic"
    refcache.clear()
    url = f"sqlite:///{tmp_path_factory.mktemp('generic') / 'g.sqlite3'}"
    upgrade(url)
    engine = make_engine(url)
    maker = make_sessionmaker(engine)
    with maker() as s:
        pack.set_active(s, "generic")
        s.add(AppSetting(key="setup.done", value=True))
        load_all(s)
        s.add(User(username="admin", password_hash=hash_password("admin-pass-123"),
                   roles="viewer,admin,exporter,pid"))
        dev = {m: Device(display_name=f"{m} room", identity_key=f"k-{m}",
                         is_local=True) for m in ("CT", "DX", "XA", "MG", "NM")}
        s.add_all(dev.values())
        kid = Patient(patient_id="123456", pseudo_id="P-KID", sex="F",
                      birth_date=dt.date(2020, 5, 1), legacy_sha256="a" * 64)
        adult = Patient(patient_id="654321", pseudo_id="P-ADULT", sex="M",
                        birth_date=dt.date(1970, 1, 1), legacy_sha256="b" * 64)
        s.add_all([kid, adult])
        s.flush()
        when = NOW - dt.timedelta(days=3)

        def study(uid, mod, pat, desc, age_y, weight, events, **kw):
            st = Study(study_uid=uid, modality=mod, device_id=dev[mod].id, patient_id=pat.id,
                       study_datetime=when, study_description=desc, age_days=int(age_y * 365.25),
                       weight_kg=weight, n_events=len(events), source_kind="test", **kw)
            st.events = events
            s.add(st)
            return st

        study("1.1", "CT", kid, "CT craniu nativ", 6, 22, [
            Event(protocol="Head", ctdivol=25.0, dlp=400.0, ct_phantom_cm=16,
                  event_datetime=when)], total_dlp=400.0)
        study("1.2", "CT", adult, "CT abdomen pelvis contrast", 56, 85, [
            Event(protocol="Abdomen", ctdivol=12.0, dlp=600.0, ct_phantom_cm=32,
                  event_datetime=when)], total_dlp=600.0)
        study("1.3", "DX", kid, "Torace", 6, 22, [
            Event(protocol="Torace AP", view="antero-posterior", dap=0.05)], total_dap=0.05)
        study("1.4", "XA", adult, "Coronarografie", 56, 85, [
            Event(event_type="fluoro", dap=10.0, rp_dose=0.3, fluoro_time_s=200)],
              total_dap=10.0, total_rp_dose=0.3)
        study("1.5", "MG", adult, "Mamografie", 56, 85, [
            Event(laterality="L", view="cranio-caudal", agd=1.4)])
        study("1.6", "NM", adult, "Scintigrafie osoasa", 56, 85, [Event()])
        s.flush()
        classify.run(s)
        alerts.evaluate(s, list(s.scalars(select(Study.id))))
        s.commit()
    app = create_app(Settings(database_url=url), engine=engine, secret=SECRET, now=NOW)
    client = TestClient(app)
    r = client.post("/api/login", json={"username": "admin", "password": "admin-pass-123"})
    assert r.status_code == 200, r.text
    yield client, maker
    pack.fallback = old
    refcache.clear()


def test_no_romanian_data(generic):
    _, maker = generic
    with maker() as s:
        systems = set(s.scalars(select(CodeSystem.key)))
        assert not {k for k in systems if k.startswith(("ro-drl", "ro-insp"))}
        assert not {k for k in s.scalars(select(GroupScheme.key)) if k.startswith("ro-")}
        assert not {k for k in s.scalars(select(ReferenceSet.key)) if k.startswith("ro-")}
        assert {"ro-nom-ct", "ro-nom-rx", "ec-rp185"} <= systems  # the core nomenclator, RP 185


def test_pack_info(generic):
    client, _ = generic
    r = client.get("/api/pack").json()
    assert r["active"]["key"] == "generic" and r["active"]["drl_set"] is None


# streams, side effects; /api/health: no receiver runs in a test
SKIP = {"/api/events", "/api/live", "/api/logout", "/api/health"}


def test_every_get_endpoint_answers(generic):
    client, _ = generic
    from fastapi.routing import APIRoute

    failures = []
    for route in client.app.routes:
        if not isinstance(route, APIRoute) or "GET" not in route.methods:
            continue
        path = route.path
        if "{" in path or not path.startswith("/api/") or path in SKIP:
            continue
        try:
            r = client.get(path)
        except Exception as e:  # noqa: BLE001 – collect every failure
            failures.append(f"{path}: {type(e).__name__}: {e}")
            continue
        if r.status_code >= 500:
            failures.append(f"{path}: {r.status_code}")
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("path", [
    "/api/studies?q=",
    "/api/stats?q=&metric=dlp_total&by=age_band",
    "/api/stats?q=&metric=dlp_total&by=exam",
    "/api/drl/compare?q=",
    "/api/drl/local/propose?grid=icrp",
    "/api/drl/local/propose",
    "/api/drl/local/review",
    "/api/drl/local/propose?grid=national",
    "/api/protocols/compare?region=CT-CR",
    "/api/reports/grid?year=2026&quarter=4",
    "/api/reports/scan-length?year=2026&quarter=4",
    "/api/reports/effective-dose?year=2026&quarter=4",
    "/api/reports/repeats?year=2026&quarter=4",
    "/api/reports/collimation?year=2026&quarter=4",
    "/api/reports/operators?year=2026&quarter=4",
])
def test_pages_with_parameters(generic, path):
    client, _ = generic
    r = client.get(path)
    assert r.status_code < 500, r.text


def test_study_pages(generic):
    client, maker = generic
    with maker() as s:
        ids = list(s.scalars(select(Study.id)))
    for sid in ids:
        for path in (f"/api/studies/{sid}", f"/api/studies/{sid}/events",
                     f"/api/studies/{sid}/findings"):
            r = client.get(path)
            assert r.status_code < 500 and r.status_code != 404 or path.endswith(
                ("events", "findings")), (path, r.text)


def test_core_features_use_the_nomenclator(generic):
    """Without national DRL exams the features grouped by exam use RP 185 and the nomenclator."""
    from dozimetrix import ctdose

    client, maker = generic
    with maker() as s:
        ct = list(s.scalars(select(Study.id).where(Study.modality == "CT")))
        assert set(ctdose.study_regions(s, ct).values()) == {"head", "abdomen_pelvis"}
    rows = client.get("/api/reports/grid?year=2026&quarter=4").json()["rows"]
    rp185 = {"RX-HEAD-AP-PA", "RX-HEAD-LAT", "RX-THORAX-AP-PA", "RX-ABDOMEN-AP", "RX-PELVIS-AP",
             "RF-MCU", "CT-HEAD", "CT-THORAX", "CT-ABDOMEN"}
    assert rows and {r["exam"] for r in rows} <= rp185  # rows are the RP 185 exams
    local = client.get("/api/drl/local/propose").json()
    assert local["grid"] == "icrp" and local["rows"]


def test_ingest_and_maintenance(generic):
    """A study through the real import path, then every nightly maintenance task."""
    from dozimetrix import maintenance
    from dozimetrix.ingest.parse import parse
    from dozimetrix.ingest.store import Store
    from tests import dicom_factory as f

    _, maker = generic
    with maker() as s:
        assert Store(s, SECRET).store(parse(f.ct_rdsr(study_uid="9.9.9", sop_uid="9.9.9.1"))
                                      ).status == "imported"
        s.commit()
    out = maintenance.run_periodic(maker, full=True)
    bad = {k: v for k, v in out["tasks"].items() if not v["ok"]}
    assert not bad, bad


def test_paediatric_head_ct_on_body_phantom_is_flagged(generic):
    """A check that needs the exam, not a DRL, works with the nomenclator alone."""
    from dozimetrix import quality

    _, maker = generic
    with maker() as s:
        sid = s.scalar(select(Study.id).where(Study.study_uid == "1.1"))
        ev = s.scalar(select(Event).where(Event.study_id == sid))
        ev.ct_phantom_cm, ev.protocol = 32, None
        s.flush()
        rules = {f["rule"] for f in quality.study_findings(s, sid)}
        s.rollback()
    assert "phantom_32_head" in rules, rules
