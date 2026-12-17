"""Alert rules, evaluation, acknowledgement-safe re-evaluation and notifications."""

import datetime as dt

import pytest
from sqlalchemy import select

from dozimetrix import alerts, classify, notify
from dozimetrix.db.models import Alert, AlertRule, Device, Event, Patient, Study
from dozimetrix.seeds.loader import load_all

NOW = dt.datetime(2026, 11, 21, 12, 0)


@pytest.fixture
def world(session):
    load_all(session)
    dev = Device(display_name="Angio", identity_key="al-1", is_local=True)
    kid = Patient(pseudo_id="P-AL1", sex="M", patient_id="SECRET-ID", name="SECRET^NAME")
    session.add_all([dev, kid])
    session.flush()
    return dev, kid


def _study(session, dev, pat, uid, when, **kw):
    s = Study(study_uid=uid, device_id=dev.id, patient_id=pat.id, study_datetime=when,
              source_kind="test", **kw)
    session.add(s)
    session.flush()
    return s


def _alerts(session, study):
    return {r.key: a for a, r in session.execute(
        select(Alert, AlertRule).join(AlertRule).where(Alert.study_id == study.id))}


def test_seed_keeps_edited_rules(session, world):
    rule = session.scalar(select(AlertRule).filter_by(key="fluoro-kar-5gy"))
    rule.threshold = 2.0
    session.flush()
    load_all(session)
    assert session.scalar(select(AlertRule).filter_by(key="fluoro-kar-5gy")).threshold == 2.0


def test_threshold_cumulative_and_reevaluation(session, world):
    dev, kid = world
    first = _study(session, dev, kid, "al.1", NOW - dt.timedelta(days=30), modality="XA",
                   total_rp_dose=3.0, total_dap=40.0, age_days=4000)
    second = _study(session, dev, kid, "al.2", NOW, modality="XA", total_rp_dose=5.5,
                    total_dap=60.0, age_days=4030)
    alerts.evaluate(session, [first.id, second.id])
    assert _alerts(session, first) == {}
    got = _alerts(session, second)
    assert set(got) == {"fluoro-kar-5gy", "fluoro-kar-cumulative-90d"}
    assert got["fluoro-kar-5gy"].severity == "alert"
    assert got["fluoro-kar-5gy"].message == "Ka,r total 5500 mGy ≥ 5000 mGy"
    assert got["fluoro-kar-cumulative-90d"].value == pytest.approx(8.5)

    # acknowledged alerts survive re-evaluation unchanged; open ones follow the value
    got["fluoro-kar-5gy"].status = "acknowledged"
    second.total_rp_dose = 6.0
    session.flush()
    stats = alerts.evaluate(session, [second.id])
    assert stats["new"] == 0 and stats["updated"] == 1
    got = _alerts(session, second)
    assert got["fluoro-kar-5gy"].value == 5.5 and got["fluoro-kar-5gy"].status == "acknowledged"
    assert got["fluoro-kar-cumulative-90d"].value == pytest.approx(9.0)


def test_paediatric_ct_and_drl_ratio(session, world):
    dev, kid = world
    s = _study(session, dev, kid, "al.3", NOW, modality="CT", ctdivol_max=55.0,
               age_days=900, study_description="Head^CEREBRAL_SPIRAL_NATIV (Child)")
    s.events = [Event(protocol="Head", ctdivol=55.0, dlp=1700.0)]  # CT-CAP 1-4 y: 800
    grown = Patient(pseudo_id="P-AL2", sex="F")  # another patient: no 48 h repeat-CT alert
    session.add(grown)
    session.flush()
    adult = _study(session, dev, grown, "al.4", NOW, modality="CT", ctdivol_max=55.0,
                   age_days=40 * 366, study_description="Head^HeadRoutine (Adult)")
    session.flush()
    classify.run(session)
    alerts.evaluate(session, [s.id, adult.id])
    got = _alerts(session, s)
    assert set(got) == {"ct-ctdivol-paed-50", "drl-2x"}
    assert got["drl-2x"].message.startswith("CT-CAP: 1700 mGy·cm = 2.1 × DRL 800 mGy·cm")
    assert "ct-ctdivol-paed-50" not in _alerts(session, adult)  # adult: paediatric rule off


def _paed_ct(session, dev, kid, dlp, uid="al.ladder"):
    s = _study(session, dev, kid, uid, NOW, modality="CT", ctdivol_max=20.0,
               age_days=900, study_description="Head^CEREBRAL_SPIRAL_NATIV (Child)")
    s.events = [Event(protocol="Head", ctdivol=20.0, dlp=dlp)]  # CT-CAP 1-4 y: DRL 800
    session.flush()
    classify.run(session)
    return s


def test_a_study_keeps_only_the_highest_rung_of_a_ladder(session, world):
    dev, kid = world
    s = _paed_ct(session, dev, kid, 4200.0)  # 5.25 x DRL: past both 2x and 5x
    alerts.evaluate(session, [s.id])
    got = _alerts(session, s)
    assert "drl-5x" in got and "drl-2x" not in got
    assert got["drl-5x"].message.startswith("CT-CAP: 4200 mGy·cm = 5.2 × DRL")


def test_escalation_supersedes_the_open_lower_alert_but_not_an_acknowledged_one(session, world):
    dev, kid = world
    s = _paed_ct(session, dev, kid, 1700.0)  # 2.1 x: only the 2x rung
    alerts.evaluate(session, [s.id])
    assert set(_alerts(session, s)) == {"drl-2x"} and _alerts(session, s)["drl-2x"].status == "open"
    s.events[0].dlp = 4200.0  # a later dose report: now 5.25 x
    session.flush()
    stats = alerts.evaluate(session, [s.id])
    got = _alerts(session, s)
    assert stats["new"] == 1 and stats["superseded"] == 1
    assert got["drl-5x"].status == "open" and got["drl-2x"].status == "superseded"
    assert alerts.open_count(session) == 1  # the superseded one is not an open alert
    assert [a["rule"] for a in alerts.listing(session, "open", 10)] == ["drl-5x"]
    top = alerts.listing(session, "open", 10)[0]
    assert top["also"] == ["Exam dose ≥ 2 × national DRL"]
    assert alerts.listing(session, "superseded", 10)[0]["rule"] == "drl-2x"
    assert not any(a["rule"] == "drl-2x" for a in alerts.listing(session, "all", 10))
    # evaluating again changes nothing
    assert alerts.evaluate(session, [s.id])["superseded"] == 0
    from dozimetrix.api import data
    panel = data._alerts(session, s.id)  # the study page: the top alert, with what it replaced
    assert [(p["rule"], p["also"]) for p in panel] == [
        ("drl-5x", ["Exam dose ≥ 2 × national DRL"])]

    # an acknowledged lower alert keeps its acknowledgement when a higher rung is added
    s2 = _paed_ct(session, dev, kid, 1700.0, uid="al.ladder2")
    alerts.evaluate(session, [s2.id])
    _alerts(session, s2)["drl-2x"].status = "acknowledged"
    s2.events[0].dlp = 4200.0
    session.flush()
    alerts.evaluate(session, [s2.id])
    got = _alerts(session, s2)
    assert got["drl-2x"].status == "acknowledged" and got["drl-5x"].status == "open"


def test_age_ranges_do_not_split_a_ladder(session, world):
    """A child under 6 above 60 mGy used to raise both the under-6 (50) and the under-18 (60)
    rule: the 60 now swallows the 50; a younger child below 60 keeps the 50 alone."""
    dev, kid = world
    hot = _study(session, dev, kid, "al.age1", NOW, modality="CT", ctdivol_max=64.0, age_days=900,
                 study_description="Abdomen^Abdomen (Child)")
    other = Patient(pseudo_id="P-AL3", sex="F")
    session.add(other)
    session.flush()
    warm = _study(session, dev, other, "al.age2", NOW, modality="CT", ctdivol_max=55.0,
                  age_days=900, study_description="Abdomen^Abdomen (Child)")
    teen = Patient(pseudo_id="P-AL4", sex="F")
    session.add(teen)
    session.flush()
    big = _study(session, dev, teen, "al.age3", NOW, modality="CT", ctdivol_max=85.0,
                 age_days=16 * 366, study_description="Abdomen^Abdomen (Child)")
    alerts.evaluate(session, [hot.id, warm.id, big.id])
    ctdi = lambda st: {k for k in _alerts(session, st) if k.startswith("ct-ctdivol")}  # noqa: E731
    assert ctdi(hot) == {"ct-ctdivol-paed-60"}
    assert ctdi(warm) == {"ct-ctdivol-paed-50"}
    assert ctdi(big) == {"ct-ctdivol-80"}


def test_head_rules_apply_to_head_studies_and_unknown_regions_only(session, world):
    """The CTDIvol rules rest on AAPM head notification values: a lumbar CT above 60 mGy
    does not raise them; a head CT does; a study with no exam code is still checked."""
    dev, kid = world
    assert {r.key for r in session.scalars(select(AlertRule).filter_by(region="head"))} >= {
        "ct-ctdivol-80", "ct-ctdivol-paed-50", "ct-ctdivol-paed-60"}
    head = _study(session, dev, kid, "al.reg1", NOW, modality="CT", ctdivol_max=64.0,
                  age_days=900, study_description="Head^CEREBRAL_SPIRAL_NATIV (Child)")
    head.events = [Event(protocol="Head", ctdivol=64.0, dlp=900.0)]
    p2 = Patient(pseudo_id="P-AL5", sex="F")
    session.add(p2)
    session.flush()
    lumbar = _study(session, dev, p2, "al.reg2", NOW, modality="CT", ctdivol_max=64.0,
                    age_days=16 * 366, study_description="Coloana lombara CT (Child)")
    lumbar.events = [Event(protocol="Lombar", ctdivol=64.0, dlp=1000.0)]
    session.flush()
    classify.run(session)
    from dozimetrix import ctdose
    regions = ctdose.study_regions(session, [head.id, lumbar.id])
    assert regions[head.id] == "head" and regions[lumbar.id] != "head", regions
    alerts.evaluate(session, [head.id, lumbar.id])
    ctdi = lambda st: {k for k in _alerts(session, st) if k.startswith("ct-ctdivol")}  # noqa: E731
    assert ctdi(head) == {"ct-ctdivol-paed-60"}
    assert ctdi(lumbar) == set()
    p3 = Patient(pseudo_id="P-AL6", sex="F")
    session.add(p3)
    session.flush()
    unknown = _study(session, dev, p3, "al.reg3", NOW, modality="CT", ctdivol_max=64.0,
                     age_days=16 * 366, study_description="Unmapped exam")
    session.flush()  # no events, never classified: its region is not known
    alerts.evaluate(session, [unknown.id])
    assert ctdi(unknown) == {"ct-ctdivol-paed-60"}


def test_superseded_alerts_are_not_notified_and_not_flagged(session, world):
    from dozimetrix.api import data

    dev, kid = world
    s = _paed_ct(session, dev, kid, 1700.0)
    alerts.evaluate(session, [s.id])
    s.events[0].dlp = 4200.0
    session.flush()
    alerts.evaluate(session, [s.id])
    assert _alerts(session, s)["drl-2x"].status == "superseded"
    flags = data.study_flags(session, [s.id])[s.id]
    assert [f["text"] for f in flags if f["kind"] == "drl"] == ["Exam dose ≥ 5 × national DRL"]
    session.scalar(select(AlertRule).filter_by(key="drl-2x")).notify = True
    session.scalar(select(AlertRule).filter_by(key="drl-5x")).notify = True
    session.flush()
    sent = []
    cfg = notify.NotifySettings(ntfy_url="http://x/t")
    notify.dispatch(session, cfg, NOW, {"ntfy": lambda c, m: sent.append(m)})
    assert sent  # the highest rung is sent ...
    assert not any("2 ×" in m.title for m in sent)  # ... the superseded 2x alert is not


def test_listing_and_notifications_without_identifiers(session, world):
    dev, kid = world
    old = _study(session, dev, kid, "al.5", NOW - dt.timedelta(days=10), modality="XA",
                 total_rp_dose=6.0, age_days=4000, study_description="Cardiac")
    new = _study(session, dev, kid, "al.6", NOW - dt.timedelta(hours=2), modality="XA",
                 total_rp_dose=7.0, age_days=4000, study_description="Cardiac")
    alerts.evaluate(session, [old.id, new.id])
    listed = alerts.listing(session)
    assert {x["kind"] for x in listed if x["study_id"] == new.id} == {"KA,R", "CUMUL."}
    kar = next(x for x in listed if x["study_id"] == new.id and x["kind"] == "KA,R")
    assert kar["level"] == "alert" and kar["title"] == "Cardiac · Angio"
    assert listed[0]["study_id"] == new.id  # newest study first

    sent = []
    cfg = notify.NotifySettings(base_url="https://dose.example", ntfy_url="http://x/t")
    stats = notify.dispatch(session, cfg, NOW, {"ntfy": lambda c, m: sent.append(m)})
    assert stats["historical"] >= 1 and stats["sent_ntfy"] >= 1
    body = "\n".join(m.title + m.body for m in sent)
    assert "SECRET" not in body and "P-AL1" not in body
    assert f"https://dose.example/study.html?id={new.id}" in body and sent[0].urgent
    assert notify.dispatch(session, cfg, NOW, {"ntfy": lambda c, m: sent.append(m)}) == {}


def test_notification_failures_retry_then_give_up(session, world):
    dev, kid = world
    s = _study(session, dev, kid, "al.7", NOW, modality="XA", total_rp_dose=6.0,
               age_days=4000)
    alerts.evaluate(session, [s.id])
    cfg = notify.NotifySettings(ntfy_url="http://x/t")

    def boom(c, m):
        raise OSError("down")

    for i in range(notify.MAX_TRIES):
        notify.dispatch(session, cfg, NOW, {"ntfy": boom})
        a = _alerts(session, s)["fluoro-kar-5gy"]
        assert a.notify_error.startswith(f"failed (try {i + 1})")
    assert a.notified_at is not None  # given up after MAX_TRIES


def test_partial_channel_failure_retries_only_the_failed_channel(session, world):
    dev, kid = world
    s = _study(session, dev, kid, "al.8", NOW, modality="XA", total_rp_dose=6.0,
               age_days=4000)
    alerts.evaluate(session, [s.id])
    cfg = notify.NotifySettings(smtp_host="h", email_to=["a@b"], ntfy_url="http://x/t")
    calls = {"email": 0, "ntfy": 0}
    mail_up = False

    def ntfy(c, m):
        calls["ntfy"] += 1

    def email(c, m):
        calls["email"] += 1
        if not mail_up:
            raise OSError("smtp down")

    senders = {"email": email, "ntfy": ntfy}
    notify.dispatch(session, cfg, NOW, senders)
    a = _alerts(session, s)["fluoro-kar-5gy"]
    assert a.notified_at is None and a.notified_channels == "ntfy"
    assert a.notify_error.startswith("failed (try 1)")
    mail_up = True
    notify.dispatch(session, cfg, NOW, senders)
    assert a.notified_at is not None and a.notify_error is None
    assert a.notified_channels == "email,ntfy"
    assert calls == {"email": 2, "ntfy": 1}  # ntfy was not sent a second time


def test_no_channel_keeps_recent_alerts_until_one_is_set_up(session, world):
    dev, kid = world
    recent = _study(session, dev, kid, "al.9", NOW - dt.timedelta(hours=1), modality="XA",
                    total_rp_dose=6.0, age_days=4000)
    old = _study(session, dev, kid, "al.10", NOW - dt.timedelta(days=9), modality="XA",
                 total_rp_dose=6.0, age_days=4000)
    alerts.evaluate(session, [recent.id, old.id])
    stats = notify.dispatch(session, notify.NotifySettings(), NOW)
    assert stats["no_channel"] >= 1 and stats["historical"] >= 1
    a = _alerts(session, recent)["fluoro-kar-5gy"]
    assert a.notified_at is None  # kept: a channel set up later still sends it
    assert _alerts(session, old)["fluoro-kar-5gy"].notify_error == "not sent (historical)"
    sent = []
    notify.dispatch(session, notify.NotifySettings(ntfy_url="http://x/t"), NOW,
                    {"ntfy": lambda c, m: sent.append(m)})
    assert a.notified_at is not None and len(sent) >= 1


def test_ui_settings_override_toml_and_secrets_are_sealed(session):
    from dozimetrix import secretbox
    from dozimetrix.db.models import AppSetting

    key = b"k" * 32
    toml = {"base_url": "https://old.example", "ntfy_url": "http://toml/t", "smtp_port": 25}
    assert notify.load_settings(session, toml, key).channels == ["ntfy"]
    session.add(AppSetting(key=notify.SETTINGS_KEY, value={
        "smtp_host": "mail", "email_to": ["a@b.ro"],
        "smtp_password_enc": secretbox.seal(key, "s3cret"), "bogus": "ignored"}))
    session.flush()
    cfg = notify.load_settings(session, toml, key)
    assert cfg.base_url == "https://old.example" and cfg.ntfy_url == "http://toml/t"
    assert cfg.smtp_port == 25 and cfg.channels == ["email", "ntfy"]
    assert cfg.smtp_password == "s3cret" and not hasattr(cfg, "bogus")
    # another site secret: the password cannot be opened, so it is left unset (not crashed)
    assert notify.load_settings(session, toml, b"z" * 32).smtp_password is None
    with pytest.raises(RuntimeError):
        notify.send_test(notify.NotifySettings(), "email")


def test_site_web_address_and_spool_retention(session, tmp_path):
    import os
    import time

    from dozimetrix import siteconf
    from dozimetrix.db.session import make_sessionmaker
    from dozimetrix.net.spool import Spool, SpoolWorker

    assert siteconf.clean({"base_url": " https://dose.example/ "}) == {"base_url": "https://dose.example"}
    for bad in ({"base_url": "ftp://x"}, {"spool_retention_days": -3}):
        with pytest.raises(siteconf.SiteConfError):
            siteconf.clean(bad)
    cfg = notify.load_settings(session, {"base_url": "https://toml"}, b"k" * 32)
    assert cfg.base_url == "https://toml"
    siteconf.save(session, {"base_url": "https://ui", "spool_retention_days": 5})
    session.flush()
    assert notify.load_settings(session, {"base_url": "https://toml"}, b"k" * 32).base_url == "https://ui"
    maker = make_sessionmaker(session.get_bind())
    session.commit()
    assert siteconf.spool_retention(maker, 0) == 5 and siteconf.spool_retention(None, 7) == 7
    # the receiver prunes with the UI's value, not the toml's 0 (keep everything)
    spool = Spool(tmp_path / "spool")
    old, new = spool.failed / "old.dcm", spool.failed / "new.dcm"
    old.write_bytes(b"x"), new.write_bytes(b"x")
    os.utime(old, (time.time() - 9 * 86400,) * 2)
    w = SpoolWorker(spool, maker, b"k" * 32, retention_days=0)
    assert w.prune() == 1 and not old.exists() and new.exists()


def test_per_patient_rules_alert_once_per_window(session, world):
    dev, kid = world
    ids = []
    for i in range(14):  # 14 radiography studies in 14 weeks, evaluated newest first
        s = _study(session, dev, kid, f"rc.{i}", NOW - dt.timedelta(weeks=i), modality="DX",
                   age_days=3000)
        ids.append(s.id)
    for sid in ids:
        alerts.evaluate(session, [sid])
    rule = session.scalar(select(AlertRule).filter_by(key="rx-count-paed-12m"))
    raised = list(session.scalars(select(Alert).filter_by(rule_id=rule.id)))
    assert len(raised) == 1 and raised[0].value >= 10
    # the alert lists every study of the patient in its window, the triggering one flagged
    rows = alerts.window_studies(session, raised[0].id)
    assert len(rows) == raised[0].value and sum(r["current"] for r in rows) == 1
    assert rows[-1]["current"] and [r["time"] for r in rows] == sorted(r["time"] for r in rows)
    assert alerts.window_studies(session, 10**9) is None


def test_ct_dose_rules_and_repeat(session, world):
    dev, kid = world
    first = _study(session, dev, kid, "ct.1", NOW - dt.timedelta(days=200), modality="CT",
                   total_dlp=2600.0, ctdivol_max=20.0, age_days=4000)
    second = _study(session, dev, kid, "ct.2", NOW - dt.timedelta(hours=30), modality="CT",
                    total_dlp=1500.0, ctdivol_max=62.0, age_days=4200)
    third = _study(session, dev, kid, "ct.3", NOW, modality="CT", total_dlp=4100.0,
                   ctdivol_max=30.0, age_days=4201)
    alerts.evaluate(session, [first.id, second.id, third.id])
    assert _alerts(session, first) == {}
    assert set(_alerts(session, second)) == {"ct-ctdivol-paed-60"}  # Σ 4100 < 5000
    got = _alerts(session, third)
    assert set(got) == {"ct-dlp-4000", "ct-dlp-cumulative-paed-12m", "ct-repeat-48h"}
    assert got["ct-dlp-cumulative-paed-12m"].value == pytest.approx(8200.0)
    assert got["ct-repeat-48h"].value == 2
    kinds = {x["rule"]: x["kind"] for x in alerts.listing(session)}
    assert kinds["ct-dlp-4000"] == "DLP" and kinds["ct-repeat-48h"] == "REPEAT"


def test_cumulative_peak_skin_dose(session, world):
    dev, kid = world
    a = _study(session, dev, kid, "ps.1", NOW - dt.timedelta(days=40), modality="XA",
               psd_mgy=1800.0, age_days=5000)
    b = _study(session, dev, kid, "ps.2", NOW, modality="XA", psd_mgy=1500.0, age_days=5040)
    alerts.evaluate(session, [a.id, b.id])
    assert "fluoro-psd-cumulative-90d" not in _alerts(session, a)
    got = _alerts(session, b)["fluoro-psd-cumulative-90d"]
    assert got.severity == "alert" and got.value == pytest.approx(3300.0)
    assert got.message == "Σ 3300 mGy in 2 studies / 90 d ≥ 3000 mGy"


def test_pregnant_patient(session, world):
    dev, _kid = world
    mother = Patient(pseudo_id="P-AL3", sex="F")
    session.add(mother)
    session.flush()
    ct = _study(session, dev, mother, "pg.1", NOW, modality="CT", age_days=30 * 366,
                pregnant=True, gestation_weeks=12)
    rx = _study(session, dev, mother, "pg.2", NOW, modality="DX", age_days=30 * 366,
                pregnant=True)
    unknown = _study(session, dev, mother, "pg.3", NOW - dt.timedelta(days=9), modality="RF",
                     age_days=30 * 366)
    no = _study(session, dev, mother, "pg.4", NOW - dt.timedelta(days=5), modality="CT",
                age_days=30 * 366, pregnant=False)
    alerts.evaluate(session, [ct.id, rx.id, unknown.id, no.id])
    got = _alerts(session, ct)["pregnant"]
    assert got.severity == "alert" and got.message == (
        "Pregnant patient, 12 weeks: CT — conceptus dose: no estimate (body region unknown): "
        "check whether the uterus was in the beam")
    for s in (rx, unknown, no):  # radiography is out of the default scope; NULL is not True
        assert "pregnant" not in _alerts(session, s)
    row = next(x for x in alerts.listing(session) if x["rule"] == "pregnant")
    assert (row["kind"], row["value"]) == ("PREGNANT", "12 weeks")


def test_silent_device(session, world):
    dev, kid = world
    quiet = Device(display_name="Quiet room", identity_key="al-2", is_local=True)
    session.add(quiet)
    session.flush()
    last = NOW - dt.timedelta(days=5)
    for d in range(30):  # one study a day on the busy device, then nothing for 5 days
        _study(session, dev, kid, f"sl.{d}", last - dt.timedelta(days=d), modality="DX")
    for d in range(3):  # a room that is quiet anyway never counts as silent
        _study(session, quiet, kid, f"sq.{d}", last - dt.timedelta(days=7 * d), modality="DX")
    assert alerts.evaluate_devices(session, NOW - dt.timedelta(days=2)) == {}
    stats = alerts.evaluate_devices(session, NOW)
    assert stats["new"] == 1
    a = session.scalar(select(Alert))
    assert a.value == pytest.approx(5.0) and a.study_datetime == NOW
    assert a.message.startswith("Angio: no studies for 5.0 days")
    assert session.get(Study, a.study_id).study_uid == "sl.0"  # the device's latest study
    # one alert per silent spell: a later run refreshes its value
    assert alerts.evaluate_devices(session, NOW + dt.timedelta(days=1))["updated"] == 1
    row = alerts.listing(session)[0]
    assert (row["kind"], row["value"], row["title"]) == ("SILENT", "6.0 days", "Angio")
    assert alerts.window_studies(session, a.id) == []
    # silent for longer than 90 days: a retired room, not raised
    retired = Device(display_name="Old room", identity_key="al-3", is_local=True)
    session.add(retired)
    session.flush()
    for d in range(30):
        _study(session, retired, kid, f"so.{d}", NOW - dt.timedelta(days=100 + d),
               modality="DX")
    assert alerts.evaluate_devices(session, NOW + dt.timedelta(days=1))["new"] == 0
    # a decommissioned device is skipped altogether, even when it would be silent
    gone = Device(display_name="Gone room", identity_key="al-4", is_local=True,
                  decommissioned=True)
    session.add(gone)
    session.flush()
    for d in range(30):
        _study(session, gone, kid, f"sg.{d}", last - dt.timedelta(days=d), modality="DX")
    assert alerts.evaluate_devices(session, NOW + dt.timedelta(days=1))["new"] == 0
    assert gone.id not in alerts._local_devices(session)
    # notifications date it when seen, not by the (old) study
    sent = []
    cfg = notify.NotifySettings(ntfy_url="https://ntfy.invalid/x")
    notify.dispatch(session, cfg, NOW + dt.timedelta(days=1, hours=1),
                    {"ntfy": lambda c, m: sent.append(m)})
    assert len(sent) == 1 and "Latest study: DX" in sent[0].body


def test_device_drift(session, world):
    dev, kid = world
    start = NOW - dt.timedelta(days=98)
    n = 0

    def ct(when, dlp):
        nonlocal n
        n += 1
        s = _study(session, dev, kid, f"dr.{n}", when, modality="CT", total_dlp=dlp,
                   age_days=900, study_description="Head^CEREBRAL_SPIRAL_NATIV (Child)")
        s.events = [Event(protocol="Head", ctdivol=30.0, dlp=dlp)]

    for i in range(40):  # 12 weeks at ~400 mGy·cm, then two weeks at ~800
        ct(start + dt.timedelta(days=2 * i), 380.0 + i % 5 * 10)
    for i in range(12):
        ct(NOW - dt.timedelta(days=13) + dt.timedelta(hours=12 * i), 800.0)
    session.flush()
    classify.run(session)
    assert alerts.evaluate_devices(session, NOW - dt.timedelta(days=7))["new"] == 0  # 1 week
    for i in range(12):
        ct(NOW - dt.timedelta(days=6) + dt.timedelta(hours=12 * i), 820.0)
    session.flush()
    classify.run(session)
    assert alerts.evaluate_devices(session, NOW)["new"] == 1
    a = session.scalar(select(Alert))
    assert a.value == pytest.approx(820 / 400) and a.message.startswith("CT-CAP ")
    assert "· Angio: median 820 mGy·cm this week (12), 2.00× the week before" in a.message
    # not again for the same device, exam and age group within 28 days
    assert alerts.evaluate_devices(session, NOW + dt.timedelta(days=1))["new"] == 0
    assert alerts.listing(session)[0]["kind"] == "DRIFT"


def test_ssde_takes_the_highest_series(session, world):
    dev, kid = world
    s = _study(session, dev, kid, "ss.1", NOW, modality="CT", age_days=4000)
    s.events = [Event(protocol="Topogram", is_localizer=True, ssde=90.0),
                Event(protocol="Abdomen", ssde=30.0),
                Event(protocol="Abdomen late", ssde_calc=55.0)]  # no reported SSDE
    low = _study(session, dev, kid, "ss.2", NOW - dt.timedelta(days=9), modality="CT",
                 age_days=3990)
    low.events = [Event(protocol="Head", ssde=40.0, ssde_calc=70.0)]  # reported wins
    session.flush()
    alerts.evaluate(session, [s.id, low.id])
    got = _alerts(session, s)["ct-ssde-50"]
    assert got.value == 55.0
    assert got.message == "SSDE per series (reported, else calculated) 55 mGy ≥ 50 mGy " \
                          "(Abdomen late)"
    assert "ct-ssde-50" not in _alerts(session, low)


def test_ssde_from_a_topogram_estimate_does_not_alert(session, world):
    dev, kid = world
    s = _study(session, dev, kid, "ss.3", NOW, modality="CT", age_days=4000)
    s.events = [Event(protocol="Abdomen", ssde_calc=80.0, ssde_method="aapm204_body32_topo")]
    session.flush()
    alerts.evaluate(session, [s.id])
    assert "ct-ssde-50" not in _alerts(session, s)


def test_room_above_drl_two_quarters(session, world):
    dev, kid = world
    n = 0

    def quarter(start, dlp, count=20):
        nonlocal n
        for i in range(count):
            n += 1
            s = _study(session, dev, kid, f"su.{n}", start + dt.timedelta(days=3 * i),
                       modality="CT", age_days=900, total_dlp=dlp,
                       study_description="Head^CEREBRAL_SPIRAL_NATIV (Child)")
            s.events = [Event(protocol="Head", ctdivol=30.0, dlp=dlp)]  # CT-CAP 1-4 y: 800

    quarter(dt.datetime(2026, 4, 1), 1000.0)
    quarter(dt.datetime(2026, 7, 1), 900.0)
    session.flush()
    classify.run(session)
    rule = session.scalar(select(AlertRule).filter_by(key="drl-sustained-2q"))
    rule.threshold = 1.2  # Q2 1.25x, Q3 1.125x: not both
    assert alerts.evaluate_devices(session, NOW, ["drl_sustained"])["new"] == 0
    rule.threshold = 1.0
    assert alerts.evaluate_devices(session, NOW, ["drl_sustained"])["new"] == 1
    a = session.scalar(select(Alert).filter_by(rule_id=rule.id))
    assert a.value == pytest.approx(1.125)
    assert a.message.startswith("2026-Q3 CT-CAP ")
    assert a.message.endswith("· Angio: median 900 mGy·cm = 1.12× DRL 800 (20); "
                              "quarter before 1.25× (20)")
    # once per room, exam, group and quarter
    assert alerts.evaluate_devices(session, NOW + dt.timedelta(days=5))["new"] == 0
    assert alerts.listing(session)[0]["value"] == "1.12× DRL"
    # too few values in a quarter: not compared
    session.delete(a)
    for s in session.scalars(select(Study).where(Study.study_uid.in_(["su.39", "su.40"]))):
        session.delete(s)
    session.flush()
    assert alerts.evaluate_devices(session, NOW, ["drl_sustained"])["new"] == 0


def test_pet_ct_counts_as_ct_exposure(session, world):
    """The CT part of a PET/CT (stored as PT) counts in the patient's CT rules; a PET
    without a CT dose does not."""
    dev, kid = world
    pet = _study(session, dev, kid, "pt.1", NOW - dt.timedelta(hours=20), modality="PT",
                 total_dlp=3000.0, age_days=4200)
    pet_only = _study(session, dev, kid, "pt.2", NOW - dt.timedelta(hours=10), modality="PT",
                      age_days=4200)
    ct = _study(session, dev, kid, "ct.9", NOW, modality="CT", total_dlp=2500.0,
                ctdivol_max=10.0, age_days=4201)
    alerts.evaluate(session, [pet.id, pet_only.id, ct.id])
    got = _alerts(session, ct)
    assert set(got) == {"ct-dlp-cumulative-paed-12m", "ct-repeat-48h"}
    assert got["ct-dlp-cumulative-paed-12m"].value == pytest.approx(5500.0)
    assert got["ct-repeat-48h"].value == 2
    assert {r["id"] for r in alerts.window_studies(session, got["ct-repeat-48h"].id)} \
        == {pet.id, ct.id}


def test_drl_ratio_for_activity_and_mammography(session, world):
    dev, kid = world
    pet = _study(session, dev, kid, "pt.20", NOW, modality="PT", age_days=7 * 365,
                 admin_activity_mbq=400.0, study_description="PET-CT")
    pet.events = [Event(event_type="radiopharmaceutical", protocol="FDG")]
    adult = Patient(pseudo_id="P-AL2", sex="F")
    session.add(adult)
    session.flush()
    mg = _study(session, dev, adult, "mg.20", NOW, modality="MG", age_days=50 * 365)
    mg.events = [Event(view="CC", laterality="L", agd=3.0), Event(view="MLO", laterality="L",
                                                                  agd=3.0),
                 Event(view="CC", laterality="R", agd=1.0)]
    session.flush()
    classify.run(session, [pet.id, mg.id])
    alerts.evaluate(session, [pet.id, mg.id])
    a = _alerts(session, pet)["drl-2x"]  # 400 MBq in a 7-year-old: DRL 150 MBq
    assert a.value == pytest.approx(400.0) and a.message.startswith("PETCT-FDG: 400 MBq")
    b = _alerts(session, mg)["drl-2x"]  # left breast 6 mGy vs 2.65 mGy per breast
    assert b.value == pytest.approx(6.0) and b.message.startswith("MG-UNILATERAL: 6 mGy")


def test_prefetched_windows_match_per_study_queries(session, world, monkeypatch):
    """A chunk evaluated with the prefetched windows raises exactly the alerts that the
    per-study queries do (counts, sums, once-per-window), CT hybrids included."""
    dev, kid = world
    other = Patient(pseudo_id="P-AL2", sex="F")
    session.add(other)
    session.flush()
    ids = []
    for i in range(16):
        for pat, mod in ((kid, "DX"), (other, "CT" if i % 2 else "PT")):
            s = _study(session, dev, pat, f"pf.{pat.id}.{i}", NOW - dt.timedelta(weeks=i),
                       modality=mod, age_days=3000, total_dlp=400.0 if mod != "DX" else None,
                       n_events=2)
            ids.append(s.id)

    def run():
        session.execute(Alert.__table__.delete())
        session.flush()
        stats = alerts.evaluate(session, ids)
        got = {(r.key, a.study_id, round(a.value, 3), a.message) for a, r in session.execute(
            select(Alert, AlertRule).join(AlertRule))}
        return stats, got

    monkeypatch.setattr(alerts, "PREFETCH_MIN", 10**9)
    _, per_study = run()
    monkeypatch.setattr(alerts, "PREFETCH_MIN", 2)
    _, prefetched = run()
    assert per_study and prefetched == per_study


def test_modality_filter_is_the_study_lists(session, world):
    """The alert queue's modality filter: a group (DX = DX and CR), and a device's modality
    correction replaces the stored modality, as in the study list."""
    dev, kid = world
    fixed = Device(display_name="Mislabelled", identity_key="al-2", is_local=True,
                   modality_override="RF")
    session.add(fixed)
    session.flush()
    ct = _study(session, dev, kid, "mf.1", NOW, modality="CT")
    dx = _study(session, dev, kid, "mf.2", NOW, modality="DX")
    cr = _study(session, dev, kid, "mf.3", NOW, modality="CR")
    rf = _study(session, fixed, kid, "mf.4", NOW, modality="DX")  # stored DX, really RF
    ids = {ct.id, dx.id, cr.id, rf.id}

    def hit(v):
        return set(session.scalars(select(Study.id).where(alerts._modality_cond(v)))) & ids

    assert hit("DX") == {dx.id, cr.id}
    assert hit("CR") == {cr.id}
    assert hit("RF") == {rf.id}
    assert hit("CT,RF") == {ct.id, rf.id}


def test_protocol_band_mismatch(session, world):
    dev, kid = world
    other = Patient(pseudo_id="P-AL9", sex="F")
    session.add(other)
    session.flush()

    def ct(uid, pat, age_years, protocol, **kw):
        s = _study(session, dev, pat, uid, NOW - dt.timedelta(days=int(age_years * 10)),
                   modality="CT", age_days=int(age_years * 365.25), **kw)
        s.events = [Event(protocol=protocol, ctdivol=5.0, dlp=100.0),
                    Event(protocol="Topogram", is_localizer=True)]
        return s

    fits = ct("pb.1", kid, 3.0, "CT_CAP_N_1_6_ANI")
    edge = ct("pb.2", other, 7.3, "CT_CAP_N_1_6_ANI")  # within the half-year margin
    older = ct("pb.3", kid, 12.0, "CT_CAP_N_1_6_ANI")
    adult_on_child = ct("pb.4", other, 5.0, "Abdomen ADULT")
    child_on_adult = ct("pb.5", kid, 40.0, "CT PED torace")
    nameless = ct("pb.6", other, 12.0, "Head Routine")
    heavy = ct("pb.7", kid, 9.0, "CT_ABD_15_30KG", weight_kg=55.0, weight_source="measured")
    guessed = ct("pb.8", other, 9.0, "CT_ABD_15_30KG", weight_kg=55.0,
                 weight_source="estimated_reference")
    alerts.evaluate(session, [s.id for s in (fits, edge, older, adult_on_child, child_on_adult,
                                             nameless, heavy, guessed)])
    key = "protocol-band-mismatch"
    for s in (fits, edge, nameless, guessed):
        assert key not in _alerts(session, s)
    for s in (older, adult_on_child, child_on_adult, heavy):
        assert key in _alerts(session, s)
    msg = _alerts(session, older)[key].message
    assert msg == "Protocol CT_CAP_N_1_6_ANI: patient 12.0 y outside 1–7 y"
    assert "55 kg outside 15–30 kg" in _alerts(session, heavy)[key].message


def test_room_deviation_index(session, world):
    dev, kid = world
    day = NOW - dt.timedelta(days=3)

    def room(prefix, di_values):
        for i, v in enumerate(di_values):
            s = _study(session, dev, kid, f"{prefix}.{i}", day + dt.timedelta(minutes=i),
                       modality="DX", age_days=9000)
            s.events = [Event(protocol="Torace PA", dap=0.1, deviation_index=v)]

    room("di", [0.2] * 30 + [3.8] * 6 + [-2.6] * 4)  # 10 of 40 = 25 %
    rule = session.scalar(select(AlertRule).filter_by(key="device-di-15pct"))
    assert alerts.evaluate_devices(session, NOW, ["device_di"])["new"] == 1
    a = session.scalar(select(Alert).filter_by(rule_id=rule.id))
    assert a.value == pytest.approx(25.0)
    assert a.message == ("Angio: 10 of 40 exposures (25 %) with a deviation index outside "
                         "−2…+3 in 14 days (6 high, 4 low); median DI +0.2")
    assert alerts.listing(session)[0]["value"] == "25 % outside"
    # once per room and window; the threshold and the minimum counts are respected
    assert alerts.evaluate_devices(session, NOW, ["device_di"])["new"] == 0
    session.delete(a)
    rule.threshold = 30.0
    assert alerts.evaluate_devices(session, NOW, ["device_di"])["new"] == 0


def test_deviation_index_computed_from_ei_and_target():
    from dozimetrix.reports.exposure import deviation_index, outside

    assert deviation_index(1.2, 500, 250) == 1.2  # the stored value wins
    assert deviation_index(None, 500, 250) == pytest.approx(3.01, abs=0.01)
    assert outside(deviation_index(None, 500, 250)) and not outside(0.0)
    assert deviation_index(None, None, 250) is None and deviation_index(None, 100, 0) is None


def test_ct_protocol_drift(session, world):
    dev, kid = world
    n = 0

    def series(days_ago, count, kv, ma, ctdi, protocol="CT_CAP_N_1_6_ANI"):
        nonlocal n
        for i in range(count):
            n += 1
            when = NOW - dt.timedelta(days=days_ago, hours=i)
            s = _study(session, dev, kid, f"pd.{n}", when, modality="CT", age_days=900)
            s.events = [Event(protocol="Topogram", is_localizer=True),
                        Event(protocol=protocol, kvp=kv, ma=ma, rotation_time_s=0.5, pitch=1.0,
                              ctdivol=ctdi, dlp=ctdi * 15, scan_length_mm=150.0)]

    series(40, 12, 100.0, 100.0, 5.0)  # the 8 weeks before
    series(10, 5, 100.0, 100.0, 5.0, protocol="CT_ABD")  # a protocol that does not change
    series(2, 4, 100.0, 100.0, 5.0, protocol="CT_ABD")
    series(9, 4, 100.0, 100.0, 5.0, protocol="CT_ABD")
    series(2, 4, 120.0, 100.0, 7.0)  # the last two weeks: kV 100 → 120, CTDIvol +40 %
    series(9, 4, 120.0, 100.0, 7.0)
    series(40, 12, 100.0, 100.0, 5.0, protocol="CT_ABD")
    rule = session.scalar(select(AlertRule).filter_by(key="protocol-drift-25pct"))
    assert alerts.evaluate_devices(session, NOW, ["protocol_drift"])["new"] == 1
    a = session.scalar(select(Alert).filter_by(rule_id=rule.id))
    assert a.message.startswith("ct cap · Angio: kV 100 → 120; CTDIvol 5 → 7 (+40%)")
    assert "eff. mAs" not in a.message and a.value == 2.0
    assert alerts.listing(session)[0]["value"] == "2 parameters"
    # once per scanner and protocol; a one-week change is not a step
    assert alerts.evaluate_devices(session, NOW + dt.timedelta(days=3),
                                   ["protocol_drift"])["new"] == 0
    session.delete(a)
    week2 = select(Study).where(Study.study_datetime < NOW - dt.timedelta(days=8),
                                Study.study_datetime > NOW - dt.timedelta(days=12))
    for s in session.scalars(week2):
        session.delete(s)
    session.flush()
    assert alerts.evaluate_devices(session, NOW, ["protocol_drift"])["new"] == 0


def test_range_evaluation_takes_the_window_in_batches(session, world, monkeypatch):
    dev, pat = world
    base = dt.datetime(2026, 3, 1, 8)
    ids = [_study(session, dev, pat, f"r.{i}", base + dt.timedelta(days=i), modality="CT").id for i in range(5)]
    monkeypatch.setattr(alerts, "BATCH", 1)  # 20 studies a chunk
    seen = []
    monkeypatch.setattr(alerts, "evaluate", lambda s, chunk, ev: seen.append(list(chunk))
                        or alerts.Counter(new=len(chunk)))
    lines = []
    total = alerts.evaluate_range(session, base + dt.timedelta(days=1),
                                  base + dt.timedelta(days=4), progress=lines.append)
    assert [x for x in seen[0] if x in ids] == ids[1:4]  # start included, end excluded
    assert total["new"] == sum(map(len, seen)) and lines[-1].endswith("new alerts")


@pytest.mark.parametrize(("days", "hours", "steps", "full"), [
    (0, 0, 1, [0]),  # start == end: one run
    (0, 5, 2, [0, 1]),  # the end within the first day: run again at the end
    (8, 0, 9, [0, 7, 8]),  # drift weekly and at the end
])
def test_device_history_steps(session, monkeypatch, days, hours, steps, full):
    calls = []
    monkeypatch.setattr(alerts, "evaluate_devices",
                        lambda s, t, kinds: calls.append((t, kinds)) or alerts.Counter())
    start = dt.datetime(2026, 1, 1)
    lines = []
    alerts.evaluate_devices_range(session, start, start + dt.timedelta(days=days, hours=hours),
                                  progress=lines.append)
    assert len(calls) == steps and calls[-1][0] == start + dt.timedelta(days=days, hours=hours)
    assert [i for i, (_t, k) in enumerate(calls) if k == alerts.DEVICE_KINDS] == full
    assert lines[-1].startswith("devices as of")


def _ct(session, dev, pat, uid, when, desc, dlp, age_days=4000):
    s = _study(session, dev, pat, uid, when, modality="CT", study_description=desc,
               total_dlp=dlp, age_days=age_days)
    s.events = [Event(protocol="Spiral", dlp=dlp, ctdivol=dlp / 15, ct_phantom_cm=16)]
    session.flush()
    return s


HEAD, CHEST = "Head^CAP_SPIRAL_NATIV (Child)", "Torace^TORACE_SPIRAL (Child)"


@pytest.mark.parametrize("prefetch", [10**9, 2])
def test_same_exam_repeated(session, world, monkeypatch, prefetch):
    """repeat_exam counts only the studies with the same exam code, leaves a copy of a study
    out, and alerts once per window; the prefetched path agrees with the per-study one."""
    monkeypatch.setattr(alerts, "PREFETCH_MIN", prefetch)
    dev, kid = world
    old = _ct(session, dev, kid, "se.1", NOW - dt.timedelta(days=10), HEAD, 300.0)
    prev = _ct(session, dev, kid, "se.2", NOW - dt.timedelta(days=3), HEAD, 300.0)
    chest = _ct(session, dev, kid, "se.3", NOW - dt.timedelta(days=1), CHEST, 200.0)
    now = _ct(session, dev, kid, "se.4", NOW, HEAD, 300.0)
    copy = _ct(session, dev, kid, "se.5", NOW + dt.timedelta(minutes=1), HEAD, 300.0)
    classify.run(session)
    alerts.evaluate(session, [old.id, prev.id, chest.id, now.id, copy.id])
    for s in (old, prev, chest, copy):
        assert "ct-same-exam-7d" not in _alerts(session, s)
    a = _alerts(session, now)["ct-same-exam-7d"]
    assert a.value == 2 and a.message.startswith("CT-CAP: 2 studies")
    # the window lists the same exam only: not the chest CT, not the head CT 10 days before
    assert [r["id"] for r in alerts.window_studies(session, a.id)] == [prev.id, now.id]
    assert {x["rule"]: x["kind"] for x in alerts.listing(session)}["ct-same-exam-7d"] \
        == "SAME EXAM"


def test_a_copy_alone_is_no_repeat(session, world):
    dev, kid = world
    one = _ct(session, dev, kid, "cp.1", NOW, HEAD, 300.0)
    two = _ct(session, dev, kid, "cp.2", NOW + dt.timedelta(seconds=40), HEAD, 300.0)
    other = Device(display_name="CT B", identity_key="al-2", is_local=True)
    session.add(other)
    session.flush()
    three = _ct(session, other, kid, "cp.3", NOW + dt.timedelta(seconds=50), HEAD, 300.0)
    classify.run(session)
    alerts.evaluate(session, [one.id, two.id])
    assert "ct-same-exam-7d" not in _alerts(session, two)
    alerts.evaluate(session, [three.id])  # another scanner: a real second scan
    assert "ct-same-exam-7d" in _alerts(session, three)


def test_cumulative_effective_dose(session, world):
    from dozimetrix import ctdose

    dev, kid = world
    ctdose.set_rows(session, [("head", None, 16, 0.01, "test"), ("chest", None, 16, 0.02, "t")])
    a = _ct(session, dev, kid, "ed.1", NOW - dt.timedelta(days=300), HEAD, 2000.0)  # 20 mSv
    b = _ct(session, dev, kid, "ed.2", NOW - dt.timedelta(days=100), CHEST, 1000.0)  # 20 mSv
    c = _ct(session, dev, kid, "ed.3", NOW, CHEST, 600.0)  # 12 mSv
    classify.run(session)
    assert ctdose.update_effective(session) == {"studies": 3, "with_estimate": 3}
    assert c.effective_dose_msv == pytest.approx(12.0)
    alerts.evaluate(session, [a.id, b.id, c.id])
    got = _alerts(session, c)["ct-effective-50msv-12m"]
    assert got.value == pytest.approx(52.0) and got.unit == "mSv" and "52 mSv" in got.message
    assert "ct-effective-50msv-12m" not in _alerts(session, b)
    # the coefficients removed: the stored estimates go too
    ctdose.set_rows(session, [])
    ctdose.update_effective(session)
    assert c.effective_dose_msv is None


def test_new_window_rules_take_any_modality_and_five_years(session, world):
    dev, kid = world
    rule = session.scalar(select(AlertRule).filter_by(key="paed-studies-any-12m"))
    assert not rule.enabled  # ships switched off
    rule.enabled = True
    ids = [_study(session, dev, kid, f"am.{i}", NOW - dt.timedelta(days=15 * i),
                  modality=("DX", "CT", "RF")[i % 3], age_days=3000,
                  total_dlp=100.0 if i % 3 == 1 else None).id for i in range(20)]
    alerts.evaluate(session, ids)
    raised = list(session.scalars(select(Alert).filter_by(rule_id=rule.id)))
    assert len(raised) == 1 and raised[0].value == 20
    other = Patient(pseudo_id="P-AL5", sex="F")
    session.add(other)
    session.flush()
    cts = [_study(session, dev, other, f"fy.{i}", NOW - dt.timedelta(days=200 * i),
                  modality="CT", total_dlp=100.0, age_days=5000).id for i in range(8)]
    alerts.evaluate(session, cts)
    assert "ct-count-paed-5y" in _alerts(session, session.get(Study, cts[0]))
    assert "ct-count-paed-12m" not in _alerts(session, session.get(Study, cts[0]))


def test_copies_of_each_other_count_once(session, world):
    """A, a copy of A, then B: two radiography exams, not three."""
    dev, kid = world
    rule = session.scalar(select(AlertRule).filter_by(key="rx-same-exam-3x-1d"))
    rule.modality, rule.threshold = "CT", 3.0  # the same logic, with the CT exam codes
    a = _ct(session, dev, kid, "cc.1", NOW - dt.timedelta(hours=5), HEAD, 300.0)
    a2 = _ct(session, dev, kid, "cc.2", NOW - dt.timedelta(hours=5) + dt.timedelta(minutes=1),
             HEAD, 300.0)
    b = _ct(session, dev, kid, "cc.3", NOW, HEAD, 300.0)
    classify.run(session)
    alerts.evaluate(session, [a.id, a2.id, b.id])
    assert "rx-same-exam-3x-1d" not in _alerts(session, b)
    assert _alerts(session, b)["ct-same-exam-7d"].value == 2
    c = _ct(session, dev, kid, "cc.4", NOW + dt.timedelta(hours=2), HEAD, 300.0)
    classify.run(session)
    alerts.evaluate(session, [c.id])
    assert _alerts(session, c)["rx-same-exam-3x-1d"].value == 3


def test_alerts_of_a_ct_awaiting_its_dose_report_are_held(session, world):
    """A CT read from its image headers while its scanner's dose report is on the way: the
    report replaces the estimate, so its alerts wait for it (at most PROVISIONAL_HOURS)."""
    from dozimetrix import devices
    from dozimetrix.db.models import IngestedObject

    dev, kid = world
    before = Study(study_uid="al.rdsr", device_id=dev.id, modality="CT",
                   source_kind="ct_rdsr", study_datetime=NOW - dt.timedelta(days=1))
    session.add(before)  # this scanner sends dose reports
    s = _paed_ct(session, dev, kid, 4200.0)
    s.source_kind = "ct_header"
    session.add(IngestedObject(sop_instance_uid="al.h.1", study_id=s.id, source="scp",
                               status="imported", received_at=NOW - dt.timedelta(minutes=30)))
    session.flush()
    alerts.evaluate(session, [s.id])
    session.scalar(select(AlertRule).filter_by(key="drl-5x")).notify = True
    session.flush()
    assert devices.awaiting_dose_report(session, [s.id], NOW) == {s.id}
    sent = []
    cfg = notify.NotifySettings(ntfy_url="http://x/t")
    stats = notify.dispatch(session, cfg, NOW, {"ntfy": lambda c, m: sent.append(m)})
    assert stats["held_provisional"] >= 1 and not sent
    # the report arrived: sent
    s.source_kind = "ct_rdsr"
    session.flush()
    notify.dispatch(session, cfg, NOW, {"ntfy": lambda c, m: sent.append(m)})
    assert sent
    # no report came within the hold: sent with the estimate
    s.source_kind = "ct_header"
    session.flush()
    later = NOW + dt.timedelta(hours=devices.PROVISIONAL_HOURS)
    assert devices.awaiting_dose_report(session, [s.id], later) == set()
    # a scanner that never sent a dose report: nothing to wait for
    before.source_kind = "ct_header"
    session.flush()
    assert devices.awaiting_dose_report(session, [s.id], NOW) == set()


def test_test_patients_raise_no_alerts(session, world):
    dev, _ = world
    phantom = Patient(pseudo_id="P-AL-T", name="TEST^PHANTOM", is_test=True)
    session.add(phantom)
    session.flush()
    s = _study(session, dev, phantom, "al.test", NOW, modality="XA", total_rp_dose=6.0,
               total_dap=60.0, age_days=4000)
    stats = alerts.evaluate(session, [s.id])
    assert _alerts(session, s) == {} and stats["new"] == 0


def test_a_study_marked_phantom_raises_no_alerts_and_the_override_wins(session, world):
    from dozimetrix import query

    dev, kid = world
    s = _study(session, dev, kid, "al.ph1", NOW, modality="XA", total_rp_dose=6.0,
               total_dap=60.0, age_days=4000, is_test=True)
    assert alerts.evaluate(session, [s.id])["new"] == 0
    test_pat = Patient(pseudo_id="P-AL-T2", name="FANTOMA^CALIBRARE", is_test=True)
    session.add(test_pat)
    session.flush()
    real = _study(session, dev, test_pat, "al.ph2", NOW, modality="XA", total_rp_dose=6.0,
                  total_dap=60.0, age_days=4000, is_test=False)  # a patient after all
    assert alerts.evaluate(session, [real.id])["new"] > 0
    nobody = Study(study_uid="al.ph3", device_id=dev.id, study_datetime=NOW,
                   modality="XA", source_kind="test", is_test=True)
    plain = _study(session, dev, kid, "al.ph4", NOW, modality="XA")
    follows = _study(session, dev, test_pat, "al.ph5", NOW, modality="XA")  # is_test NULL: the patient's flag
    session.add(nobody)
    session.flush()
    ids = [s.id, real.id, nobody.id, plain.id, follows.id]

    def shown(q):
        conds = query.conditions(query.parse(q), NOW)
        return set(session.scalars(select(Study.id).where(Study.id.in_(ids), *conds)))

    assert shown("") == {real.id, plain.id}
    assert shown("phantom") == {s.id, nobody.id, follows.id}
    assert shown("-phantom") == {real.id, plain.id}


def test_unmarking_a_phantom_reopens_only_the_alerts_the_marking_acknowledged(session, world):
    dev, kid = world
    s = _study(session, dev, kid, "al.ph6", NOW, modality="XA", total_rp_dose=6.0,
               total_dap=60.0, age_days=4000)
    alerts.evaluate(session, [s.id])
    raised = _alerts(session, s)
    assert raised
    first, *rest = raised.values()
    alerts.acknowledge(session, [first.id], "phys", "seen, fine", NOW)  # a person's own
    n = alerts.acknowledge(session, [a.id for a in rest], "boss", alerts.TEST_STUDY_ACK, NOW)
    assert alerts.reopen_test_acks(session, s.id) == n
    assert {a.status for a in rest} <= {"open"} and first.status == "acknowledged"
    assert first.ack_note == "seen, fine"
