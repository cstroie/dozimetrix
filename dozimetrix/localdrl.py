"""Local diagnostic reference levels (ICRP 135): propose from local data, adopt, review.

**Proposal.** For every examination of the national DRL vocabulary and every patient group
of the chosen grid, the local values are collected per room (device), exactly as the DRL
comparison collects them (``drl.collect``: CT per series, radiography / fluoroscopy per
study, mammography per study; DRL exclusions left out). Then, as ICRP 135 describes:

Two rules (``rule``):

* ``pooled`` (default, the site's rule): all rooms pooled, per exam and patient group.
  At least ``p75_n`` values (30): the **P75**. From ``min_n`` (10) to ``p75_n``: the
  **median** (P50). Fewer: no proposal (the row shows the counts, so the gap is visible).
* ``rooms`` (ICRP 135): rooms with at least ``min_n`` values count; two or more: the P75 of
  the room medians; one: its median.

Either way a row flags the rooms whose median is more than 3 times (or under a third of)
the pooled median (``outlier_rooms``): a misclassified, mis-scaled or special-purpose room
drives a DRL, so look before adopting.

Head CT series reported on the 32 cm (body) phantom are left out (their CTDIvol and DLP are
about half the 16 cm value); each row says how many (``n_phantom32``).

Grids: ``national`` (OMS 838/2025 age groups 1–4, 5–9, 10–14, ≥15 years) or ``icrp`` (the
second grid: head exams by age, body exams by weight; see grid.py). Each row shows the
national DRL (national grid) or the RP 185 EDRL (ICRP grid) where one exists.

**Adoption.** An administrator picks the rows to keep; they become a reference set with
key ``local-…``, usable wherever a reference set can be chosen (the comparison page, the
DRL summary export, the semestrial trend). Alert rules use their own thresholds.
Seeded sets are never touched; local sets can be deleted.

**Review** (Directive 2013/59 Art. 56: DRLs are reviewed regularly; typically yearly):
the adopted set against a new period — each value with the new proposal, the change, the
rooms whose median is above the local DRL, and the national / European reference.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import IO

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .db.models import Code, CodeSystem, GroupBand, GroupScheme, ReferenceSet, ReferenceValue
from .drl import QUANTITY, Item, collect
from .stats import describe

# The exams local DRLs are set on: the national DRL exams of the country pack (Romania: OMS
# 838/2025, with its age groups: the "national" grid), else the European RP 185 exams (ICRP 135
# groups only); plus, in scope "all", the nomenclator exams no DRL exam covers.
NATIONAL = "ro-drl-ms838-2025"  # the Romanian pack's (kept for the national survey, aggregate.py)
NATIONAL_SCHEME = "ro-drl-age"
EUROPEAN = "ec-rp185"


def drl_exams(session: Session) -> str:
    """The code system of the DRL exams local DRLs are set on."""
    from . import pack

    return pack.active(session).drl_system or EUROPEAN


def default_grid(session: Session) -> str:
    """``national`` where the country pack has national DRL groups, else ``icrp``."""
    from . import pack

    return "national" if pack.active(session).age_scheme else "icrp"
# modality family -> [(quantity, unit, applies_to)], as the national set measures them
QUANTITIES = {
    "CT": [("dlp", "mGy.cm", "series"), ("ctdivol", "mGy", "series"),
           ("dlp_study", "mGy.cm", "study")],
    "RX": [("dap", "Gy.cm2", "study")],
    "RF": [("dap", "Gy.cm2", "study")],
    "MG": [("mgd", "mGy", "study")],
}
FAMILY = {"CT": "CT", "DX": "RX", "CR": "RX", "RX": "RX", "RF": "RF", "XA": "RF", "MG": "MG"}
LOCAL_PREFIX = "local-"


class LocalDRLError(ValueError):
    pass


def _sig(v: float | None, digits: int = 3) -> float | None:
    if v is None or v == 0:
        return v
    return float(f"{v:.{digits}g}")


LOCAL_SYSTEMS = ("ro-nom-ct", "ro-nom-rx")  # local-only exams: nomenclator codes with no DRL
LOCAL_FAMILIES = ("CT", "RF", "RX")
LOCAL_PROJECTIONS = ("AP/PA", "LL")  # radiography: one row per view, never pooled
SCOPES = ("all", "national")


def _templates(session: Session, grid: str, scope: str = "all") -> list[dict]:
    """Every (exam, scheme, band, quantity) the grid can hold. ``scope`` all adds the
    nomenclator exams (CT, fluoroscopy) that no national DRL covers: ``local_only`` rows."""
    from . import pack

    if scope not in SCOPES:
        raise LocalDRLError("scope is all or national")
    nat = drl_exams(session)
    if grid == "national" and not pack.active(session).age_scheme:
        raise LocalDRLError("this installation has no national DRL groups: use the icrp grid")
    system = session.scalar(select(CodeSystem).filter_by(key=nat))
    if system is None:
        raise LocalDRLError("the DRL exam vocabulary is not loaded (dozimetrix seed)")
    codes = [(nat, c, False) for c in session.scalars(
        select(Code).filter_by(system_id=system.id).order_by(Code.sort_order, Code.code))]
    if scope == "all":
        from .grid import crosswalk

        covered = {(r["from_system"], r["from_code"]) for r in crosswalk()
                   if r["to_system"] == nat}
        for key in LOCAL_SYSTEMS:
            codes += [(key, c, True) for c in session.scalars(
                select(Code).join(CodeSystem).where(CodeSystem.key == key)
                .order_by(Code.sort_order, Code.code))
                if (key, c.code) not in covered
                and FAMILY.get((c.modality or "").upper()) in LOCAL_FAMILIES]
    schemes = {s.key: s for s in session.scalars(select(GroupScheme))}

    def bands(key):
        s = schemes.get(key)
        if s is None:
            raise LocalDRLError(f"group scheme {key!r} is not loaded (dozimetrix seed)")
        return [(s, b) for b in sorted(s.bands, key=lambda b: b.sort_order)]

    if grid == "national":
        per_code = {(k, c.code): bands(pack.active(session).age_scheme) for k, c, _ in codes}
    elif grid == "icrp":
        from .grid import Grid, config

        g, cfg = Grid(session), config()
        per_code = {(k, c.code): bands(cfg["age_scheme"] if g.parameter(k, c.code) == "age"
                                       else cfg["weight_scheme"]) for k, c, _ in codes}
    else:
        raise LocalDRLError("grid is national or icrp")
    out = []
    for key, c, local_only in codes:
        fam = FAMILY.get((c.modality or "").upper())
        for quantity, unit, applies_to in QUANTITIES.get(fam, []):
            for pj in (LOCAL_PROJECTIONS if local_only and fam == "RX" else (None,)):
                for scheme, band in per_code[(key, c.code)]:
                    out.append({"code": c, "system": key, "local_only": local_only,
                                "scheme": scheme, "band": band, "quantity": quantity,
                                "unit": unit, "applies_to": applies_to, "projection": pj})
    return out


def references(session: Session, grid: str) -> dict[tuple, float]:
    """(exam, band, quantity) -> the national DRL (national grid) or RP 185 EDRL (icrp),
    in the local unit."""
    if grid == "icrp":
        from .reports.grid import edrl

        return edrl(session)
    from . import pack

    set_key = pack.active(session).drl_set
    rs = session.scalar(select(ReferenceSet).filter_by(key=set_key)) if set_key else None
    if rs is None:  # the pack has no national DRLs (or they are not loaded)
        return {}
    out = {}
    for rv, code, band in session.execute(
            select(ReferenceValue, Code.code, GroupBand.key)
            .join(Code, Code.id == ReferenceValue.exam_code_id)
            .outerjoin(GroupBand, GroupBand.id == ReferenceValue.band_id)
            .where(ReferenceValue.set_id == rs.id)):
        factor = QUANTITY.get(rv.quantity, (None, {}))[1].get(rv.unit)
        if factor:
            out[(code, band, rv.quantity)] = rv.value / factor
    return out


def _collect(session: Session, conds: list, items: list[Item], exams: list[tuple[str, str]],
             estimated_weights: bool = True) -> tuple[dict, dict]:
    """drl.collect per room, leaving out head CT series reported on the 32 cm (body) phantom:
    their CTDIvol / DLP are about half the 16 cm value and would pull a head DRL down. Their
    number per item is returned too, so the rows can say how many were left out."""
    from .db.models import Event
    from .grid import Grid

    g = Grid(session)
    head = {it.key for it, (system, exam) in zip(items, exams, strict=True)
            if it.quantity in ("dlp", "dlp_study", "ctdivol")
            and g.parameter(system, exam) == "age"}
    heads = [it for it in items if it.key in head]
    rest = [it for it in items if it.key not in head]
    got = collect(session, conds, rest, by_device=True, estimated_weights=estimated_weights)
    if heads:
        not32 = or_(Event.ct_phantom_cm.is_(None), Event.ct_phantom_cm != 32)
        got.update(collect(session, [*conds, not32], heads, by_device=True,
                           estimated_weights=estimated_weights))
        p32 = collect(session, [*conds, Event.ct_phantom_cm == 32], heads,
                      estimated_weights=estimated_weights)
    else:
        p32 = {}
    return got, {k: sum(len(v) for v in d.values()) for k, d in p32.items()}


RULES = ("pooled", "rooms")
P75_N = 30
OUTLIER = 3.0


def _room_rule(per_dev: dict, min_n: int, names: dict, rule: str = "pooled",
               p75_n: int = P75_N) -> dict:
    rooms = []
    every = []
    for dev, vals in per_dev.items():
        d = describe(vals)
        every += vals
        rooms.append({"device": dev, "device_name": names.get(dev, f"Device {dev}"),
                      "n": d["n"], "median": d["median"], "counts": d["n"] >= min_n})
    rooms.sort(key=lambda r: -r["n"])
    medians = [r["median"] for r in rooms if r["counts"]]
    pooled = describe(every) if every else {"n": 0, "median": None, "p75": None}
    if rule == "rooms":
        if len(medians) >= 2:
            value, method = describe(medians)["p75"], "p75_rooms"
        elif medians:
            value, method = medians[0], "median_room"
        else:
            value, method = None, None
    elif pooled["n"] >= max(p75_n, min_n):
        value, method = pooled["p75"], "p75"
    elif pooled["n"] >= min_n:
        value, method = pooled["median"], "median"
    else:
        value, method = None, None
    pm = pooled["median"]
    outliers = [r["device_name"] for r in rooms
                if r["counts"] and pm and r["median"] is not None
                and not (1 / OUTLIER <= r["median"] / pm <= OUTLIER)]
    return {"rooms": rooms, "n": pooled["n"], "pooled_median": pm,
            "n_rooms": len(medians), "value": _sig(value), "method": method,
            "outlier_rooms": outliers,
            # where our own exams stand even when there are too few for a DRL: the pooled
            # median and P75, indicative only (shown greyed, never adopted by default)
            "indicative": {"n": pooled["n"], "p50": _sig(pm), "p75": _sig(pooled.get("p75"))}
            if pooled["n"] else None}


def _status(value: float | None, ref: float | None) -> str | None:
    if value is None or not ref:
        return None
    r = value / ref
    return "below" if r <= 1 else "above" if r <= 1.5 else "well_above"


def propose(session: Session, conds: list, grid: str = "", min_n: int = 10,
            estimated_weights: bool = False, rule: str = "pooled",
            p75_n: int = P75_N, scope: str = "all") -> dict:
    """Proposed local DRLs for the studies ``conds`` selects (put the period in conds)."""
    from .devices import device_names

    if rule not in RULES:
        raise LocalDRLError("rule is pooled or rooms")
    grid = grid or default_grid(session)
    templates = _templates(session, grid, scope)
    items = [Item(key=i, exam_code_id=t["code"].id, quantity=t["quantity"], unit=t["unit"],
                  applies_to=t["applies_to"], scheme=t["scheme"].key,
                  parameter=t["scheme"].parameter, band=t["band"].key,
                  projection=t["projection"])
             for i, t in enumerate(templates)]
    got, p32 = _collect(session, conds, items, [(t["system"], t["code"].code) for t in templates],
                        estimated_weights=estimated_weights)
    refs = references(session, grid)
    names = device_names(session)
    rows = []
    for i, t in enumerate(templates):
        per_dev = got.get(i) or {}
        if not per_dev:
            continue
        res = _room_rule(per_dev, min_n, names, rule, p75_n)
        ref = None if t["local_only"] else refs.get(
            (t["code"].code, t["band"].key, t["quantity"]))
        rows.append({
            "exam": t["code"].code, "system": t["system"], "local_only": t["local_only"],
            "projection": t["projection"], "exam_meaning": t["code"].meaning,
            "modality": t["code"].modality, "scheme": t["scheme"].key,
            "band": t["band"].key, "band_label": t["band"].label,
            "quantity": t["quantity"], "unit": t["unit"], "applies_to": t["applies_to"],
            **res, "reference": _sig(ref),
            "n_phantom32": p32.get(i, 0),  # left out: head series on the 32 cm phantom
            "ratio": res["value"] / ref if res["value"] and ref else None,
            "status": _status(res["value"], ref)})
    rows = _study_dlp_where_it_differs(rows)
    return {"grid": grid, "scope": scope, "min_n": min_n, "rule": rule, "p75_n": p75_n,
            "estimated_weights": estimated_weights,
            "reference_kind":
            "national DRL (OMS 838/2025)" if grid == "national" else "EDRL (RP 185)",
            "rows": rows}


def _notes(rule: str, min_n: int, p75_n: int) -> str:
    how = (f"P75 with at least {p75_n} values, else the median (at least {min_n}); "
           "rooms pooled" if rule == "pooled" else
           f"P75 of the room medians (rooms with ≥ {min_n} values); a single room: its median")
    return f"{how}. CT per series; radiography and fluoroscopy per study. [rule={rule} " \
           f"p75_n={p75_n} min_n={min_n}]"


def _parse_notes(notes: str | None) -> tuple[str, int]:
    m = re.search(r"\[rule=(\w+) p75_n=(\d+)", notes or "")
    return (m.group(1), int(m.group(2))) if m else ("rooms", P75_N)  # sets made before the rule


STUDY_DLP_MIN_FACTOR = 1.2


def _study_dlp_where_it_differs(rows: list[dict]) -> list[dict]:
    """The study DLP row stays only where it says something the series DLP does not: the
    examination's DLP at least 1.2 times a series' (several phases or regions in one study).
    Each kept row says how many series' worth it is (``series_factor``). Where it is the same
    as a series (a head scan), the extra row is noise and is dropped."""
    series = {(r["system"], r["exam"], r["band"], r["projection"]): r["pooled_median"]
              for r in rows if r["quantity"] == "dlp"}
    out = []
    for r in rows:
        if r["quantity"] != "dlp_study":
            out.append(r)
            continue
        one = series.get((r["system"], r["exam"], r["band"], r["projection"]))
        if one and r["pooled_median"] and r["pooled_median"] >= STUDY_DLP_MIN_FACTOR * one:
            r["series_factor"] = round(r["pooled_median"] / one, 1)
            out.append(r)
    return out


def adopt(session: Session, rows: list[dict], *, name: str, grid: str, start: dt.date,
          end: dt.date, min_n: int, query: str, now: dt.datetime | None = None,
          rule: str = "pooled", p75_n: int = P75_N) -> ReferenceSet:
    """A new local reference set from the chosen proposal rows (value may be edited)."""
    now = now or dt.datetime.now()
    grid = grid or default_grid(session)
    name = (name or "").strip()
    if not name:
        raise LocalDRLError("a name is required")
    if not rows:
        raise LocalDRLError("choose at least one value")
    codes = {(k, c.code): c for k, c in session.execute(
        select(CodeSystem.key, Code).join(Code, Code.system_id == CodeSystem.id)
        .where(CodeSystem.key.in_([drl_exams(session), *LOCAL_SYSTEMS])))}
    bands = {(s.key, b.key): b for s in session.scalars(select(GroupScheme)) for b in s.bands}
    key = f"{LOCAL_PREFIX}{grid}-{now:%Y%m%d-%H%M%S}"
    rs = ReferenceSet(
        key=key, name=name[:255], valid_from=now.date(),
        source=f"Local DRL (Dozimetrix): {start.isoformat()} – {end.isoformat()}, "
               f"{'national age groups' if grid == 'national' else 'ICRP 135 / RP 185 groups'}"
               f", query {query or '(all)'!s}"[:512],
        notes=_notes(rule, min_n, p75_n))
    session.add(rs)
    for r in rows:
        code = codes.get((r.get("system") or drl_exams(session), r.get("exam")))
        band = bands.get((r.get("scheme"), r.get("band")))
        q = r.get("quantity")
        if code is None or band is None or q not in QUANTITY:
            raise LocalDRLError(f"unknown exam / group / quantity: {r.get('exam')} "
                                f"{r.get('band')} {q}")
        try:
            value = float(r["value"])
        except (KeyError, TypeError, ValueError):
            raise LocalDRLError(f"{code.code} {band.key} {q}: no value") from None
        if value <= 0:
            raise LocalDRLError(f"{code.code} {band.key} {q}: the value must be positive")
        if r.get("unit") not in QUANTITY[q][1]:
            raise LocalDRLError(f"{code.code} {q}: unit {r.get('unit')!r} not supported")
        rs.values.append(ReferenceValue(exam_code=code, band=band, quantity=q, value=value,
                                        unit=r["unit"], projection=r.get("projection"),
                                        applies_to=r.get("applies_to") or "study"))
    session.flush()
    return rs


def delete(session: Session, key: str) -> dict:
    if not key.startswith(LOCAL_PREFIX):
        raise LocalDRLError("only local reference sets can be deleted (the others are "
                            "bundled and reloaded by dozimetrix seed)")
    rs = session.scalar(select(ReferenceSet).filter_by(key=key))
    if rs is None:
        raise LocalDRLError(f"unknown reference set {key!r}")
    out = {"key": rs.key, "name": rs.name, "values": len(rs.values)}
    session.delete(rs)
    session.flush()
    return out


def review(session: Session, set_key: str, conds: list, min_n: int = 10,
           rule: str | None = None, p75_n: int | None = None) -> dict:
    """An adopted local set against the period ``conds`` selects."""
    from .devices import device_names

    rs = session.scalar(select(ReferenceSet).filter_by(key=set_key))
    if rs is None:
        raise LocalDRLError(f"unknown reference set {set_key!r}")
    set_rule, set_p75 = _parse_notes(rs.notes)  # the rule the set was made with, by default
    rule, p75_n = rule or set_rule, p75_n or set_p75
    m = re.match(rf"{LOCAL_PREFIX}(national|icrp)-", rs.key)
    grid = m.group(1) if m else "national"
    vals = session.execute(
        select(ReferenceValue, Code, GroupBand, GroupScheme, CodeSystem.key)
        .join(Code, Code.id == ReferenceValue.exam_code_id)
        .join(CodeSystem, CodeSystem.id == Code.system_id)
        .outerjoin(GroupBand, GroupBand.id == ReferenceValue.band_id)
        .outerjoin(GroupScheme, GroupScheme.id == GroupBand.scheme_id)
        .where(ReferenceValue.set_id == rs.id)
        .order_by(Code.sort_order, Code.code, GroupBand.sort_order, ReferenceValue.quantity)
    ).all()
    items = [Item(key=i, exam_code_id=rv.exam_code_id, quantity=rv.quantity, unit=rv.unit,
                  applies_to=rv.applies_to, scheme=sc.key if sc else None,
                  parameter=sc.parameter if sc else None, band=b.key if b else None,
                  projection=rv.projection)
             for i, (rv, _c, b, sc, _k) in enumerate(vals)]
    got, p32 = _collect(session, conds, items, [(k, c.code) for _rv, c, _b, _sc, k in vals])
    refs = references(session, grid)
    names = device_names(session)
    rows = []
    for i, (rv, code, band, _sc, system) in enumerate(vals):
        res = _room_rule(got.get(i) or {}, min_n, names, rule, p75_n)
        # collect() returns values in the set's unit; references are in the local unit
        factor = QUANTITY[rv.quantity][1].get(rv.unit, 1.0)
        local = rv.value
        over = [r for r in res["rooms"] if r["counts"] and r["median"] > local]
        new = res["value"]
        ref = None if system != drl_exams(session) else refs.get(
            (code.code, band.key if band else None, rv.quantity))
        ref = ref * factor if ref else None
        rows.append({
            "exam": code.code, "exam_meaning": code.meaning, "system": system,
            "local_only": system != drl_exams(session), "projection": rv.projection,
            "band": band.key if band else None, "band_label": band.label if band else None,
            "quantity": rv.quantity, "unit": rv.unit, "local_drl": rv.value,
            "new_value": new,
            "change_pct": round((new / local - 1) * 100, 1) if new is not None and local
            else None,
            "n": res["n"], "n_rooms": res["n_rooms"], "method": res["method"],
            "outlier_rooms": res["outlier_rooms"],
            "n_phantom32": p32.get(i, 0),
            "rooms_above": [{"device_name": r["device_name"], "n": r["n"],
                             "median": _sig(r["median"])} for r in over],
            "reference": _sig(ref),
            "status": _status(new, ref)})
    return {"set": rs.key, "name": rs.name, "source": rs.source,
            "valid_from": rs.valid_from.isoformat() if rs.valid_from else None,
            "grid": grid, "min_n": min_n, "rule": rule, "p75_n": p75_n, "rows": rows}


def write_review_xlsx(rep: dict, target: IO, info: dict[str, object]) -> None:
    from .export.xlsx import XlsxWriter

    status = {"below": "≤ referință", "above": "≤ 1,5 × referință",
              "well_above": "> 1,5 × referință", None: ""}
    with XlsxWriter(target) as wb:
        about = wb.sheet("Informatii", ["Câmp", "Valoare"], [30, 90])
        for k, v in [("Raport", "Revizuirea nivelurilor de referință locale (NRD locale)"),
                     ("Set", f"{rep['name']} ({rep['set']})"), ("Adoptat", rep["valid_from"]),
                     ("Sursa", rep["source"]), *info.items(),
                     ("Metodă", f"P75 de la {rep['p75_n']} valori, altfel mediana (min. "
                                f"{rep['min_n']}); toate sălile împreună"
                      if rep["rule"] == "pooled" else
                      f"P75 al medianelor pe sală (săli cu ≥ {rep['min_n']} "
                      "valori); o singură sală: mediana ei"),
                     ("Referință", "NRD național (OMS 838/2025)" if rep["grid"] == "national"
                      else "EDRL (RP 185)")]:
            about.row([k, v])
        ws = wb.sheet("Revizuire", ["Examinare", "Cod", "Grupa", "Mărime", "Unitate",
                                    "NRD local", "Valoare nouă", "Schimbare %", "n",
                                    "Săli", "Săli peste NRD local", "Referință", "Stare"],
                      [30, 16, 14, 9, 9, 10, 11, 10, 7, 6, 40, 10, 16])
        for r in rep["rows"]:
            ws.row([r["exam_meaning"], r["exam"], r["band_label"], r["quantity"], r["unit"],
                    r["local_drl"], r["new_value"], r["change_pct"], r["n"], r["n_rooms"],
                    "; ".join(f"{x['device_name']} ({x['median']}, n {x['n']})"
                              for x in r["rooms_above"]) or None,
                    r["reference"], status[r["status"]]])
