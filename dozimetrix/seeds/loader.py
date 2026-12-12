"""Load bundled seed data (idempotent: re-running updates in place, never duplicates).

The core's seeds (this folder) and the installation's country pack's (``packs/<key>/seeds/``,
see pack.py): the same file names, read core first."""

from __future__ import annotations

import csv
import json
import tomllib
from importlib import resources
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import (
    Code,
    CodeSystem,
    GroupBand,
    GroupScheme,
    ReferenceSet,
    ReferenceValue,
    UnitConversion,
)

SEEDS = Path(str(resources.files(__package__)))


def _toml(name: str) -> dict:
    with (SEEDS / name).open("rb") as fh:
        return tomllib.load(fh)


def _csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _get_or_new(session: Session, model, **key):
    obj = session.scalar(select(model).filter_by(**key))
    if obj is None:
        obj = model(**key)
        session.add(obj)
    return obj


def _key(session: Session) -> str:
    from .. import pack

    return pack.active(session).key


def load_code_systems(session: Session) -> list[str]:
    from .. import pack

    report = []
    key = _key(session)
    # the pack's own names of core lists (names/systems.toml, names/<system>.csv): the codes
    # stay, the meanings are in the pack's language
    names = {m["key"]: m for m in pack.read_toml_lists("names/systems.toml", "system", key)}
    for meta in pack.read_toml_lists("systems.toml", "system", key):
        meta = {**meta, **names.get(meta["key"], {})}
        cs = _get_or_new(session, CodeSystem, key=meta["key"])
        for f in ("name", "version", "source", "author", "licence"):
            setattr(cs, f, meta.get(f))
        session.flush()
        existing = {c.code: c for c in session.scalars(select(Code).filter_by(system_id=cs.id))}
        rows = _csv(pack.seed_file(f"codes/{meta['key']}.csv", key))
        local = {r["code"]: r for r in pack.read_csv(f"names/{meta['key']}.csv", key)}
        for i, r in enumerate(rows):
            if r["code"] in local:
                r = {**r, **{k: v for k, v in local[r["code"]].items() if k != "code"}}
            c = existing.get(r["code"]) or Code(system_id=cs.id, code=r["code"])
            c.meaning = r["meaning"]
            c.chapter = r["chapter"] or None
            c.modality = r["modality"] or None
            c.attributes = json.loads(r["attributes"]) if r["attributes"] else None
            c.sort_order = i
            session.add(c)
        report.append(f"code system {meta['key']}: {len(rows)} codes")
    session.flush()
    return report


def load_group_schemes(session: Session) -> list[str]:
    from .. import pack

    report = []
    for meta in pack.read_toml_lists("group_schemes.toml", "scheme", _key(session)):
        gs = _get_or_new(session, GroupScheme, key=meta["key"])
        gs.name, gs.parameter, gs.source = meta["name"], meta["parameter"], meta.get("source")
        session.flush()
        existing = {b.key: b for b in gs.bands}
        for i, b in enumerate(meta["bands"]):
            band = existing.get(b["key"]) or GroupBand(scheme_id=gs.id, key=b["key"])
            band.label = b["label"]
            band.lower, band.lower_unit = b.get("lower"), b.get("lower_unit")
            band.upper, band.upper_unit = b.get("upper"), b.get("upper_unit")
            band.sort_order = i
            if band not in gs.bands:
                gs.bands.append(band)
        report.append(f"group scheme {meta['key']}: {len(meta['bands'])} bands")
    session.flush()
    return report


def load_reference_sets(session: Session) -> list[str]:
    from .. import pack

    report = []
    key = _key(session)
    bands = {
        (s.key, b.key): b
        for s in session.scalars(select(GroupScheme))
        for b in s.bands
    }
    for meta in pack.read_toml_lists("reference_sets.toml", "set", key):
        system = session.scalar(select(CodeSystem).filter_by(key=meta["exam_system"]))
        if system is None:
            raise ValueError(f"reference set {meta['key']}: unknown system {meta['exam_system']}")
        codes = {c.code: c for c in session.scalars(select(Code).filter_by(system_id=system.id))}
        rs = _get_or_new(session, ReferenceSet, key=meta["key"])
        rs.name, rs.source, rs.notes = meta["name"], meta.get("source"), meta.get("notes")
        rs.values.clear()  # values are fully owned by the seed file
        session.flush()
        rows = _csv(pack.seed_file(f"drl/{meta['key']}.csv", key))
        for r in rows:
            if r["exam"] not in codes:
                raise ValueError(f"{meta['key']}: unknown exam code {r['exam']}")
            band = None
            if r["band"]:
                band = bands.get((r["scheme"], r["band"]))
                if band is None:
                    raise ValueError(f"{meta['key']}: unknown band {r['scheme']}/{r['band']}")
            rs.values.append(ReferenceValue(
                exam_code=codes[r["exam"]], band=band, quantity=r["quantity"],
                value=float(r["value"]), unit=r["unit"], applies_to=r["applies_to"],
            ))
        report.append(f"reference set {meta['key']}: {len(rows)} values")
    session.flush()
    return report


def load_unit_conversions(session: Session) -> list[str]:
    rows = _csv(SEEDS / "unit_conversions.csv")
    for r in rows:
        uc = _get_or_new(session, UnitConversion, quantity=r["quantity"], from_unit=r["from_unit"])
        uc.to_unit, uc.factor = r["to_unit"], float(r["factor"])
    session.flush()
    return [f"unit conversions: {len(rows)}"]


def load_alert_rules(session: Session) -> list[str]:
    """Add the default alert rules that are missing; never overwrite an existing rule."""
    from ..db.models import AlertRule

    existing = set(session.scalars(select(AlertRule.key)))
    added = 0
    for r in _toml("alert_rules.toml")["rule"]:
        if r["key"] in existing:
            continue
        session.add(AlertRule(**{"enabled": True, **r}))  # a default may ship switched off
        added += 1
    session.flush()
    return [f"alert rules: {added} added, {len(existing)} kept"]


def _adult_panel(panel: dict) -> dict:
    """An adult-only install has one age group: a panel by age group is drawn by device."""
    p = dict(panel)
    if p.get("by") == "age_band":
        p["by"] = "device"
        if p.get("series") == "device":
            p["series"] = ""
    elif p.get("series") == "age_band":
        p["series"] = "device" if p.get("by") != "device" else ""
    return p


def default_workspaces(key: str | None = None) -> list[dict]:
    """The default chart workspaces, core then pack: a pack's entry of the same name replaces
    the core's, ``skip = true`` leaves it out. In file order."""
    from .. import pack

    out: dict[str, dict] = {}
    for w in pack.read_toml_lists("workspaces.toml", "workspace", key):
        out.pop(w["name"], None)  # a replaced one takes the pack's place in the order
        if not w.get("skip"):
            out[w["name"]] = w
    return list(out.values())


def load_workspaces(session: Session) -> list[str]:
    """Publish the default chart workspaces that were never added; never overwrite one an
    admin changed, never bring back one an admin removed (``seeds.workspaces`` keeps the
    names added so far). Waits for the first account (the wizard seeds again once the pack and
    the population are chosen), so they follow both."""
    from .. import population, settings_keys
    from .. import setup as _setup
    from ..db.models import AppSetting, SharedView

    if _setup.needs_admin(session) and not _setup.is_done(session):
        return ["chart workspaces: after the first account"]

    mark = session.get(AppSetting, settings_keys.SEEDED_WORKSPACES) or AppSetting(
        key=settings_keys.SEEDED_WORKSPACES, value=[])
    seeded = list(mark.value or [])
    adult = population.get(session) == "adult"
    top = session.scalar(select(SharedView.position).where(SharedView.kind == "workspace")
                         .order_by(SharedView.position.desc()).limit(1)) or 0
    views = {v.name: v for v in session.scalars(select(SharedView).where(SharedView.kind == "workspace"))}
    added = updated = 0
    for w in default_workspaces(_key(session)):
        name = w["name"]
        panels = [_adult_panel(p) if adult else dict(p) for p in w["panels"]]
        if name in seeded or name in views:
            if name not in seeded:
                seeded.append(name)
            updated += _refresh_workspace(views.get(name), {"q": w["q"], "panels": panels})
            continue
        added += 1
        session.add(SharedView(kind="workspace", name=name, position=top + added,
                               value={"q": w["q"], "panels": panels, "modality": w["modality"],
                                      "seeded": True,  # Reset brings back the seed's panels
                                      "default": {"q": w["q"], "panels": panels}}))
        seeded.append(name)
    mark.value = seeded
    session.merge(mark)
    session.flush()
    return [f"chart workspaces: {added} added, {updated} updated, {len(seeded) - added - updated} kept"]


def _refresh_workspace(view, default: dict) -> int:
    """A seeded workspace when the seed file changed: one nobody edited takes the new panels; an
    edited one keeps its own and gets the new ones as its Reset. 1 when the panels changed."""
    if view is None or not (view.value or {}).get("seeded"):
        return 0  # an admin's own workspace of the same name, or one that was never seeded
    old = view.value.get("default")
    if old == default:
        return 0
    value = dict(view.value, default=default)
    untouched = {"q": view.value.get("q"), "panels": view.value.get("panels")} == old
    if untouched:
        value.update(default)
    view.value = value  # a new dict: the JSON column sees the change
    return int(untouched)


def load_all(session: Session) -> list[str]:
    return (
        load_code_systems(session)
        + load_group_schemes(session)
        + load_reference_sets(session)
        + load_unit_conversions(session)
        + load_alert_rules(session)
        + load_workspaces(session)
    )
