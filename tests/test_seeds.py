from sqlalchemy import func, select

from dozimetrix.db.models import Code, CodeSystem, ReferenceSet, ReferenceValue
from dozimetrix.seeds.loader import load_all


def _counts(session):
    return (session.scalar(select(func.count()).select_from(Code)),
            session.scalar(select(func.count()).select_from(ReferenceValue)))


def test_seed_is_idempotent(session):
    load_all(session)
    first = _counts(session)
    load_all(session)
    assert _counts(session) == first
    assert first[0] > 600 and first[1] == 142 + 53 + 32  # + RP 180 adult set


def _value(session, set_key, exam, band, quantity):
    rs = session.scalar(select(ReferenceSet).filter_by(key=set_key))
    for v in rs.values:
        if v.exam_code.code == exam and (v.band.key if v.band else None) == band \
                and v.quantity == quantity:
            return v.value, v.unit, v.applies_to
    raise AssertionError((set_key, exam, band, quantity))


def test_reference_values_spot_checks(session):
    load_all(session)
    # Order MS 838/2025 Table 4 (CT, per scan sequence)
    assert _value(session, "ro-ms838-2025", "CT-CAP", "1-4y", "dlp") == (800, "mGy.cm", "series")
    assert _value(session, "ro-ms838-2025", "CT-TORACE", "10-14y", "dlp")[0] == 460
    # single-value rows belong to the >=15 y column
    assert _value(session, "ro-ms838-2025", "CT-SINUS", "15y+", "dlp")[0] == 350
    assert _value(session, "ro-ms838-2025", "RX-RENOVEZICALA", "10-14y", "dap")[0] == 1.24
    assert _value(session, "ro-ms838-2025", "XA-PTCA", None, "dap") == (60, "Gy.cm2", "study")
    # RP 185 Table 10.2b
    assert _value(session, "ec-rp185-2018", "CT-HEAD", "0-3mo", "dlp")[0] == 300
    assert _value(session, "ec-rp185-2018", "CT-ABDOMEN", "50-80kg", "ctdivol")[0] == 13


def test_national_codes_are_per_section(session):
    load_all(session)
    rx = session.scalar(select(CodeSystem).filter_by(key="ro-insp-1255-rx"))
    xa = session.scalar(select(CodeSystem).filter_by(key="ro-insp-1255-xa"))
    c1_rx = session.scalar(select(Code).filter_by(system_id=rx.id, code="C1"))
    c1_xa = session.scalar(select(Code).filter_by(system_id=xa.id, code="C1"))
    assert c1_rx.meaning.startswith("Craniu")
    assert c1_xa.meaning.startswith("Coronarografie")


def test_rp180_adult_reference_values(session):
    """RP 180 part 2, Tables 2.4, 2.6, 2.10, 2.11: most common national adult DRLs."""
    load_all(session)
    assert _value(session, "ec-rp180-2014", "CT-HEAD", None, "dlp") == (1000, "mGy.cm", "study")
    assert _value(session, "ec-rp180-2014", "CT-ABDOMEN", None, "ctdivol")[0] == 25
    assert _value(session, "ec-rp180-2014", "RX-CHEST-PA", None, "dap") == (160, "mGy.cm2", "study")
    assert _value(session, "ec-rp180-2014", "RF-BARIUM-MEAL", None, "dap") == (18, "Gy.cm2", "study")


def test_rp180_values_are_for_adults_only(session):
    from dozimetrix import reference
    load_all(session)
    ref = reference.CTReference(session)
    codes = {"ec-rp180": "CT-HEAD"}
    year = 365.25
    assert ref.for_series(codes, 30 * year, 70)["dlp"] == 1000
    assert ref.for_series(codes, 10 * year, 35)["dlp"] is None
    assert ref.for_series(codes, None, None)["dlp"] is None


def _views(session):
    from dozimetrix.db.models import SharedView

    return {v.name: v for v in session.scalars(select(SharedView).filter_by(kind="workspace"))}


def _admin(session):
    from dozimetrix.db.models import User

    session.add(User(username="seed-admin", password_hash="x", roles="admin"))
    session.flush()


def test_default_workspaces_are_added_once_and_never_overwritten(session):
    from dozimetrix.seeds.loader import default_workspaces, load_workspaces

    assert load_workspaces(session) == ["chart workspaces: after the first account"]
    _admin(session)
    load_workspaces(session)
    views = _views(session)
    names = [w["name"] for w in default_workspaces()]
    assert set(names) <= set(views) and "CT · Head" in names and "DX · Chest" in names
    for w in default_workspaces():
        assert 3 <= len(w["panels"]) <= 4, w["name"]  # not crowded
    head = views["CT · Head"]
    assert head.value["modality"] == "CT" and head.value["default"]["panels"] == head.value["panels"]
    # an admin's change stays; a removed one does not come back
    head.value = {**head.value, "panels": head.value["panels"][:1]}
    session.delete(views["DX · Chest"])
    session.flush()
    assert load_workspaces(session) == [f"chart workspaces: 0 added, 0 updated, {len(names)} kept"]
    views = _views(session)
    assert len(views["CT · Head"].value["panels"]) == 1 and "DX · Chest" not in views


def test_a_changed_seed_reaches_untouched_workspaces_and_the_reset_of_edited_ones(session, monkeypatch):
    from dozimetrix.seeds import loader

    _admin(session)
    loader.load_workspaces(session)
    views = _views(session)
    views["CT · Head"].value = {**views["CT · Head"].value, "q": "date:30d"}  # an admin's edit
    session.flush()
    seed = loader.default_workspaces()
    new = [dict(w, panels=w["panels"][:3]) if w["name"] in ("CT · Head", "CT · Chest") else w for w in seed]
    monkeypatch.setattr(loader, "default_workspaces", lambda key=None: new)
    assert loader.load_workspaces(session) == [f"chart workspaces: 0 added, 1 updated, {len(seed) - 1} kept"]
    views = _views(session)
    chest, head = views["CT · Chest"].value, views["CT · Head"].value
    assert len(chest["panels"]) == 3 and chest["default"]["panels"] == chest["panels"]
    assert head["q"] == "date:30d" and len(head["panels"]) == 4 and len(head["default"]["panels"]) == 3
    assert loader.load_workspaces(session) == [f"chart workspaces: 0 added, 0 updated, {len(seed)} kept"]


def test_an_adult_install_charts_head_ct_by_device(session):
    from dozimetrix import population
    from dozimetrix.seeds.loader import load_workspaces

    _admin(session)
    population.set_(session, "adult")
    load_workspaces(session)
    panels = _views(session)["CT · Head"].value["panels"]
    assert not any("age_band" in (p.get("by"), p.get("series")) for p in panels)
    assert any(p.get("by") == "device" for p in panels)


def test_a_pack_replaces_or_skips_a_default_workspace(tmp_path, monkeypatch):
    from dozimetrix import pack
    from dozimetrix.seeds.loader import default_workspaces

    seeds = tmp_path / "seeds"
    seeds.mkdir()
    (seeds / "workspaces.toml").write_text(
        '[[workspace]]\nname = "PET"\nskip = true\n\n'
        '[[workspace]]\nname = "CT · Head"\nmodality = "CT"\nq = "date:90d"\n'
        'panels = [{ type = "sdrl", modality = "CT" }]\n', encoding="utf-8")
    monkeypatch.setattr(pack, "seed_roots", lambda key=None: [pack.CORE_SEEDS, seeds])
    ws = {w["name"]: w for w in default_workspaces()}
    assert "PET" not in ws and ws["CT · Head"]["q"] == "date:90d"
