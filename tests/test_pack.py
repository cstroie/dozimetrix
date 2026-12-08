"""Country packs: which one is active, and what the generic (no country) pack leaves out."""

import pytest

from dozimetrix import localdrl, nationalid, pack, quality, refcache, reference, regulations
from dozimetrix.db.models import AppSetting
from dozimetrix.seeds.loader import load_all
from dozimetrix.specs import loader


@pytest.fixture
def no_fallback(monkeypatch):
    monkeypatch.setattr(pack, "fallback", None)
    refcache.clear()


def test_manifests():
    packs = pack.available()
    assert {"generic", "ro"} <= set(packs)
    assert not packs["generic"].has_national_drl and packs["generic"].id_schemes == ()
    ro = packs["ro"]
    assert (ro.drl_system, ro.drl_set, ro.age_scheme) == (
        "ro-drl-ms838-2025", "ro-ms838-2025", "ro-drl-age")
    assert ro.id_schemes == ("ro_cnp",)


def test_fresh_install_is_generic_legacy_install_is_romanian(session, no_fallback):
    assert pack.active(session).key == "generic"
    session.add(AppSetting(key="setup.done", value=True))
    session.flush()
    refcache.clear()
    assert pack.active(session).key == "ro"  # wizard done before packs: Romanian
    session.delete(session.get(AppSetting, "setup.done"))
    session.flush()
    pack.set_active(session, "generic")  # chosen in the wizard
    assert pack.active(session).key == "generic"
    with pytest.raises(pack.PackError):
        pack.set_active(session, "ro")  # fixed once chosen
    with pytest.raises(KeyError):
        pack.set_active(session, "xx")


def _choose(session, key):
    """A fresh install of `key` (the choice itself is fixed once made)."""
    row = session.get(AppSetting, "pack")
    if row is not None:
        session.delete(row)
        session.flush()
    pack.set_active(session, key)


def test_generic_compares_with_no_national_drl(session, no_fallback):
    load_all(session)
    _choose(session, "generic")
    assert localdrl.references(session, "national") == {}
    assert quality.national_drl(session) == {}
    assert [s for s, _, _ in reference.sources(session)] == ["ec-rp185", "ec-rp180"]
    assert pack.default_set(session) == "ec-rp185-2018"
    _choose(session, "ro")
    load_all(session)  # the wizard loads the chosen pack's seeds
    assert quality.national_drl(session)
    assert [s for s, _, _ in reference.sources(session)] == ["ro-drl-ms838-2025", "ec-rp185", "ec-rp180"]


def test_national_id_follows_the_pack(session, no_fallback):
    cnp = "1800101" + "40001"
    cnp += str(nationalid.ro_cnp_check_digit(cnp))
    _choose(session, "generic")
    assert nationalid.parse(cnp) is None
    _choose(session, "ro")
    assert nationalid.parse(cnp) is not None


def test_specs_and_regulations_follow_the_pack():
    ro = set(loader.discover(None, "ro").specs)
    generic = set(loader.discover(None, "generic").specs)
    assert "ro-insp-1255-quarterly" in ro and "ro-insp-1255-quarterly" not in generic
    assert generic < ro and not any(s.startswith("ro-") for s in generic)
    keys = {d["key"] for d in regulations.documents("generic")}
    assert "ro-oms-1255-2016" not in keys and "icrp-135-2017" in keys
    assert "ro-oms-1255-2016" in {d["key"] for d in regulations.documents("ro")}


def test_population_defaults(session):
    from dozimetrix import population

    assert population.get(session) == "mixed" and population.has_children(session)
    assert population.age_scheme(session) == "ro-drl-age"  # the ro pack's groups
    population.set_(session, "adult")
    assert not population.has_children(session)
    assert population.age_scheme(session) == "ext-head-age"
    _choose(session, "generic")
    population.set_(session, "paediatric")
    assert population.age_scheme(session) == "rp185-head-age"
    with pytest.raises(ValueError):
        population.set_(session, "elderly")


def test_paediatric_specs_hidden_for_adults():
    assert "dozimetrix-icrp135-grid" in loader.discover(None, "generic").specs
    assert "dozimetrix-icrp135-grid" not in loader.discover(None, "generic", children=False).specs
    assert "ro-sdnp-paediatric-survey" not in loader.discover(None, "ro", children=False).specs


def test_legacy_install_without_fallback_is_romanian(session, monkeypatch):
    """Staging as it is: wizard done, no pack stored, nothing resolved in the process yet."""
    import datetime as dt

    from dozimetrix import demographics
    from dozimetrix.db.models import Patient

    monkeypatch.setattr(pack, "fallback", None)
    monkeypatch.setattr(pack, "_current", None)
    nationalid.enable(())
    refcache.clear()
    session.add(AppSetting(key="setup.done", value=True))
    first12 = "518010140001"
    cnp = first12 + str(nationalid.ro_cnp_check_digit(first12))
    pat = Patient(patient_id=cnp, legacy_sha256="x" * 64, pseudo_id="P-T")
    session.add(pat)
    session.flush()
    demographics.reconcile(pat, dicom_sex="F", dicom_birth=dt.date(1990, 1, 1))
    assert (pat.sex, pat.birth_date) == ("M", dt.date(2018, 1, 1))  # from the CNP
    assert "ro-insp-1255-quarterly" in loader.discover(None).specs


def test_prime_without_schema_stays_generic(monkeypatch):
    monkeypatch.setattr(pack, "fallback", None)
    monkeypatch.setattr(pack, "_current", None)

    def broken():
        raise RuntimeError("no database")

    pack.prime(broken)
    assert pack.current().key == "generic"


def test_wizard_loads_the_chosen_packs_seeds(session, no_fallback):
    from sqlalchemy import select

    from dozimetrix import setup
    from dozimetrix.db.models import CodeSystem

    load_all(session)  # "Create the database": before the country is chosen, the core only
    assert "ro-drl-ms838-2025" not in set(session.scalars(select(CodeSystem.key)))
    setup.save_site(session, {"name": "Spital", "code": "SP1", "pack": "ro"})
    assert "ro-drl-ms838-2025" in set(session.scalars(select(CodeSystem.key)))
    with pytest.raises(setup.SetupError):
        setup.save_site(session, {"name": "Spital", "code": "SP1", "pack": "generic"})


def test_legacy_install_cannot_switch(session, no_fallback):
    session.add(AppSetting(key="setup.done", value=True))
    session.flush()
    with pytest.raises(pack.PackError):
        pack.set_active(session, "generic")
    pack.set_active(session, "ro")  # writing down what it already is
    assert pack.active(session).key == "ro"


def test_install_older_than_the_wizard_is_romanian(session, no_fallback):
    """Staging as it is: no wizard ever ran (no setup.done), but the Romanian DRLs are loaded."""
    from dozimetrix.db.models import CodeSystem

    assert pack.active(session).key == "generic"
    session.add(CodeSystem(key="ro-drl-ms838-2025", name="NRD"))
    session.flush()
    refcache.clear()
    assert pack.active(session).key == "ro"
    with pytest.raises(pack.PackError):
        pack.set_active(session, "generic")


def test_adult_falls_back_to_rp180_in_generic_pack(session, no_fallback):
    """No national DRL: an adult's exam is checked against RP 180, a child's is not."""
    import datetime as dt

    from dozimetrix import alerts, classify
    from dozimetrix.db.models import Device, Event, Patient, Study

    load_all(session)
    _choose(session, "generic")
    dev = Device(display_name="CT G", identity_key="g-1", is_local=True)
    adult, child = Patient(pseudo_id="P-G1", sex="M"), Patient(pseudo_id="P-G2", sex="M")
    session.add_all([dev, adult, child])
    session.flush()
    when = dt.datetime(2026, 9, 1, 10)

    def head_ct(uid, patient, age_days, dlp):
        s = Study(study_uid=uid, modality="CT", device_id=dev.id, patient_id=patient.id,
                  study_datetime=when, age_days=age_days, source_kind="test",
                  study_description="CT cap nativ")
        s.events = [Event(protocol="Head", dlp=dlp, ctdivol=60.0, scan_length_mm=dlp / 6)]
        session.add(s)
        return s

    a, c = head_ct("g.1", adult, 40 * 366, 6200.0), head_ct("g.2", child, 3000, 6200.0)
    session.flush()
    classify.run(session)

    def far(s):
        return [f for f in quality.study_findings(session, s.id)
                if f["rule"] == "dose_far_above_drl"]

    assert len(far(a)) == 1 and "RP 180" in far(a)[0]["detail"]  # 6200 > 3 × 1000
    assert far(c) == []
    alerts.evaluate(session, [a.id, c.id])
    from sqlalchemy import select

    from dozimetrix.db.models import Alert, AlertRule
    got = {(al.study_id, r.key) for al, r in session.execute(
        select(Alert, AlertRule).join(AlertRule))}
    assert (a.id, "drl-5x") in got and (c.id, "drl-5x") not in got
