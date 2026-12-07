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
    pack.set_active(session, "generic")
    assert pack.active(session).key == "generic"  # an explicit choice wins
    with pytest.raises(KeyError):
        pack.set_active(session, "xx")


def test_generic_compares_with_no_national_drl(session, no_fallback):
    load_all(session)
    pack.set_active(session, "generic")
    assert localdrl.references(session, "national") == {}
    assert quality.national_drl(session) == {}
    assert [s for s, _, _ in reference.sources(session)] == ["ec-rp185"]
    assert pack.default_set(session) == "ec-rp185-2018"
    pack.set_active(session, "ro")
    assert quality.national_drl(session)
    assert [s for s, _, _ in reference.sources(session)] == ["ro-drl-ms838-2025", "ec-rp185"]


def test_national_id_follows_the_pack(session, no_fallback):
    cnp = "1800101" + "40001"
    cnp += str(nationalid.ro_cnp_check_digit(cnp))
    pack.set_active(session, "generic")
    assert nationalid.parse(cnp) is None
    pack.set_active(session, "ro")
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
    pack.set_active(session, "generic")
    population.set_(session, "paediatric")
    assert population.age_scheme(session) == "rp185-head-age"
    with pytest.raises(ValueError):
        population.set_(session, "elderly")


def test_paediatric_specs_hidden_for_adults():
    assert "dozimetrix-icrp135-grid" in loader.discover(None, "generic").specs
    assert "dozimetrix-icrp135-grid" not in loader.discover(None, "generic", children=False).specs
    assert "ro-sdnp-paediatric-survey" not in loader.discover(None, "ro", children=False).specs
