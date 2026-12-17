"""Read-only queries behind the JSON API. Response shapes match web/data/sample/*.json."""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict

from sqlalchemy import and_, asc, desc, func, literal, select
from sqlalchemy.orm import Session

from .. import modality_profiles, refcache
from ..alerts import fluoro_thresholds
from ..db.models import Device, Event, Patient, SizeSource, Study
from ..devices import (
    awaiting_dose_report,
    device_name,
    device_names,
    overrides,
    physical_id,
    physical_ids,
)
from ..devices import label as device_label
from ..hybrid import label as modality_label
from ..patient_age import format_age
from ..qa import Factors, factor_at
from ..query import QueryError, checked_conditions, conditions, is_test_study, parse, refuse_errors
from ..reports.exposure import stored_di
from ..stats import plausible_di

YEAR_DAYS = 365.25
STALE_DAYS = 2
GROUPS = modality_profiles.GROUPS


def iso_min(t: dt.datetime | None) -> str | None:
    return t.strftime("%Y-%m-%dT%H:%M") if t else None


def iso_sec(t: dt.datetime | None) -> str | None:
    return t.strftime("%Y-%m-%dT%H:%M:%S") if t else None


def age_years(days: int | None) -> int | None:
    return None if days is None else int(days // YEAR_DAYS)


def accession_display(study: Study) -> str | None:
    if not study.accession:
        return None
    if study.accession_is_hashed:
        return "#" + study.accession[:10] + "…"
    return study.accession


def _r(x: float | None, nd: int = 4) -> float | None:
    return None if x is None else round(x, nd)


# --------------------------------------------------------------------------- overview


def overview(session: Session, now: dt.datetime, specs_dir=None) -> dict:
    day0 = (now - dt.timedelta(days=84)).date()
    day = func.date(Study.study_datetime)
    counts: dict[tuple[str, dt.date], int] = {}
    q = (select(Study.modality, day, func.count())
         .where(Study.study_datetime >= dt.datetime.combine(day0, dt.time()))
         .group_by(Study.modality, day))
    for mod, d, n in session.execute(q):
        d = d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d))
        counts[(mod, d)] = n

    def total(mods, start, end):  # [start, end) dates
        return sum(n for (m, d), n in counts.items() if m in mods and start <= d < end)

    today = now.date() + dt.timedelta(days=1)
    # only the modalities the local devices actually produce (no MG tile without a mammograph)
    # a scan of every study that changes when a device first sends a new modality: shared (refcache)
    present = refcache.cached(session, "local-modalities", lambda se: set(se.scalars(
        select(Study.modality).join(Device, Device.id == Study.device_id)
        .where(Device.is_local.is_(True)).distinct())))
    modalities = []
    for code, label, mods in GROUPS:
        if not present.intersection(mods):
            continue
        week = total(mods, today - dt.timedelta(days=7), today)
        prev = total(mods, today - dt.timedelta(days=14), today - dt.timedelta(days=7))
        weekly = [total(mods, today - dt.timedelta(days=7 * (i + 1)),
                        today - dt.timedelta(days=7 * i)) for i in reversed(range(12))]
        modalities.append({
            "code": code, "label": label, "modalities": mods, "week": week,
            "month": total(mods, today - dt.timedelta(days=30), today),
            "delta_pct": round(100 * (week - prev) / prev) if prev else 0, "weekly": weekly,
        })
    from .. import alerts, deadlines, pack, population
    from ..db.models import AppSetting
    from ..specs import loader

    marked = session.get(AppSetting, deadlines.DONE_KEY)
    return {"generated": iso_min(now), "modalities": modalities,
            "deadlines": sorted([
                *deadlines.upcoming(now.date(), (marked.value if marked else None) or [],
                                    list(loader.discover(specs_dir, pack.active(session).key,
                                                         population.has_children(session))
                                         .specs.values())),
                *deadlines.drl_reviews(session, now.date(),
                                       (marked.value if marked else None) or [])],
                key=lambda d: d["due"]),
            "alerts": alerts.listing(session, "open", 10, names=device_names(session)),
            "alerts_open": alerts.open_count(session),
            "feeds": feeds(session, now)}


# the extra overview panels (GET /api/overview/more): fetched after the page is drawn
DRL_DAYS = 90        # "this quarter": the last 90 days
DRL_MIN_N = 10       # patients in a group before its median is set against the DRL
ROOM_WEEKS = 12      # a room's usual: the 12 weeks before this one
ROOM_DRIFT = 1.3     # this week's dose this many times its usual (or 1/x) is flagged
ROOM_MIN_BASE = 5    # studies of one description before it has a usual dose


def overview_more(session: Session, now: dt.datetime, registers: bool) -> dict:
    """Doses vs DRL (last 90 days), rooms this week vs their usual, and the work to act on
    (``registers``: the user may see follow-ups and incidents)."""
    return {"drl": _overview_drl(session, now), "rooms": _overview_rooms(session, now),
            "todo": _overview_todo(session, now) if registers else None}


def _overview_drl(session: Session, now: dt.datetime) -> dict:
    from .. import drl as drl_mod
    from .. import pack

    set_key = pack.default_set(session)
    try:
        conds = checked_conditions(f"origin:local date:{DRL_DAYS}d", now, overrides(session))
        res = drl_mod.compare(session, conds, set_key, min_n=DRL_MIN_N,
                              physical=physical_ids(session), names=device_names(session))
    except drl_mod.DRLError:
        return {"set": set_key, "groups": []}
    per: dict[str, dict] = {}
    for r in res["rows"]:
        g = (r.get("groups") or [None])[0]
        if not g or g.get("ratio") is None or g["n"] < DRL_MIN_N:
            continue
        x = per.setdefault(r["group"], {"group": r["group"], "judged": 0, "above": 0,
                                        "well_above": 0, "top": []})
        x["judged"] += 1
        x["above"] += g["status"] in ("above", "well_above")
        x["well_above"] += g["status"] == "well_above"
        x["top"].append({"exam": r["exam"], "meaning": r["exam_meaning"],
                         "band": r.get("band_label"), "quantity": r["quantity"],
                         "ratio": round(g["ratio"], 2), "n": g["n"], "status": g["status"]})
    order = [c for c, _l, _m in GROUPS]
    out = sorted(per.values(), key=lambda x: order.index(x["group"]) if x["group"] in order else 99)
    for x in out:
        x["top"] = sorted(x["top"], key=lambda t: -t["ratio"])[:3]
    return {"set": set_key, "name": res.get("name"), "days": DRL_DAYS, "min_n": DRL_MIN_N,
            "groups": out}


def _overview_rooms(session: Session, now: dt.datetime) -> list[dict]:
    """Per local room: studies this week (last 7 days) and their dose against the room's usual
    for the same study description over the 12 weeks before (median of the ratios)."""
    from statistics import median as _median

    phys = physical_ids(session)
    devs = {d.id: d for d in session.scalars(select(Device).where(Device.is_local.is_(True)))}
    if not devs:
        return []
    week0 = now - dt.timedelta(days=7)
    start = week0 - dt.timedelta(weeks=ROOM_WEEKS)
    dose = func.coalesce(Study.total_dlp, Study.total_dap)
    rows = session.execute(
        select(Study.device_id, Study.modality, Study.study_datetime, Study.study_description,
               Study.total_dlp, Study.total_dap)
        .where(Study.study_datetime >= start, Study.study_datetime < now,
               Study.device_id.in_(list(devs)), dose > 0)).all()
    base: dict[tuple, list] = defaultdict(list)
    week: dict[int, list] = defaultdict(list)
    n_week: Counter = Counter()
    n_base: Counter = Counter()
    mods: dict[int, Counter] = defaultdict(Counter)
    for did, mod, when, desc_, dlp, dap in rows:
        p = phys.get(did, did)
        v = dlp if mod == "CT" else (dap or dlp)
        if not v:
            continue
        mods[p][mod] += 1
        key = (p, (desc_ or "").strip().casefold())
        if when >= week0:
            n_week[p] += 1
            week[p].append((key, v))
        else:
            n_base[p] += 1
            base[key].append(v)
    usual = {k: _median(v) for k, v in base.items() if len(v) >= ROOM_MIN_BASE}
    out = []
    for p in set(n_week) | set(n_base):
        d = devs.get(p)
        if d is None or d.decommissioned or not (n_week[p] or n_base[p] >= ROOM_WEEKS):
            continue  # nothing this week and next to nothing before: not a room to watch
        ratios = [v / usual[k] for k, v in week[p] if usual.get(k)]
        ratio = round(_median(ratios), 2) if len(ratios) >= ROOM_MIN_BASE else None
        out.append({"device_id": p, "name": d.display_name or d.station_name or f"#{p}",
                    "modality": mods[p].most_common(1)[0][0], "week": n_week[p],
                    "usual_week": round(n_base[p] / ROOM_WEEKS),
                    "dose_vs_usual": ratio, "compared": len(ratios),
                    "flag": ratio is not None and (ratio >= ROOM_DRIFT or ratio <= 1 / ROOM_DRIFT)})
    return sorted(out, key=lambda r: (-r["week"], r["name"]))


def _overview_todo(session: Session, now: dt.datetime) -> dict:
    from .. import followup, incidents

    f = followup.listing(session, "pending", now.date(), limit=0)
    inc = incidents.listing(session, "open", limit=0)
    return {"followups_open": f["counts"].get("open", 0),
            "followups_informed": f["counts"].get("informed", 0),
            "followups_overdue": f["overdue"],
            "incidents_open": inc["counts"].get("open", 0),
            "incidents_unassessed": inc["unassessed"] or 0}


def feeds(session: Session, now: dt.datetime, limit: int = 20) -> list[dict]:
    phys = physical_ids(session)
    devs = {d.id: d for d in session.scalars(select(Device).where(Device.is_local.is_(True)))}
    last: dict[int, dt.datetime] = {}
    volume: Counter = Counter()
    for d in devs.values():
        p = phys[d.id]
        if d.last_study_at and (p not in last or d.last_study_at > last[p]):
            last[p] = d.last_study_at
        volume[p] += d.n_studies or 0
    days = [(now - dt.timedelta(days=i)).date() for i in reversed(range(7))]
    day = func.date(Study.study_datetime)
    per_day: Counter = Counter()
    q = (select(Study.device_id, day, func.count())
         .where(Study.study_datetime >= dt.datetime.combine(days[0], dt.time()),
                Study.device_id.in_(list(devs)))
         .group_by(Study.device_id, day))
    for did, d, n in session.execute(q):
        d = d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d))
        per_day[(phys[did], d)] += n
    out = []
    for p, _n in volume.most_common(limit):
        if p not in devs or not volume[p] or devs[p].decommissioned:
            continue  # a decommissioned device sends nothing: not a feed to watch
        lt = last.get(p)
        stale = lt is None or (now - lt).days >= STALE_DAYS
        out.append({
            "device_id": p, "name": devs[p].display_name or devs[p].station_name or f"#{p}",
            "last_study": iso_min(lt), "status": "stale" if stale else "ok",
            "days": [{"date": d.isoformat(), "n": per_day[(p, d)]} for d in days],
        })
    return out


# ---------------------------------------------------------------------------- devices


def devices(session: Session) -> dict:
    mod_counts: dict[int, Counter] = defaultdict(Counter)
    for did, mod, n in session.execute(select(Study.device_id, Study.modality, func.count())
                                       .group_by(Study.device_id, Study.modality)):
        if did is not None:
            mod_counts[did][mod] = n
    records = []
    for d in session.scalars(select(Device).order_by(Device.n_studies.desc(), Device.id)):
        mods = mod_counts.get(d.id)
        records.append({
            "id": d.id, "physical_id": physical_id(d),
            "display_name": device_label(d),
            "manufacturer": d.manufacturer, "model": d.model_name, "serial": d.serial_number,
            "station": d.station_name, "software": d.software_versions or "",
            "institution": d.institution_name, "modality": mods.most_common(1)[0][0] if mods
            else None, "modality_override": d.modality_override, "his_policy": d.his_policy,
            "origin": "local" if d.is_local else "external", "studies": d.n_studies or 0,
            "last_study": iso_min(d.last_study_at),
            "decommissioned": bool(d.decommissioned),
            "decommissioned_on": d.decommissioned_on.isoformat() if d.decommissioned_on
            else None,
            "image_quality": bool(d.image_quality),
        })
    from .admin import dismissed

    skip = dismissed(session)
    sugg = [x for x in merge_suggestions(records) if tuple(sorted(x["record_ids"])) not in skip]
    return {"records": records, "merge_suggestions": sugg}


def merge_suggestions(records: list[dict]) -> list[dict]:
    """Group unmerged records that are probably the same physical unit."""
    rules = [
        ("same manufacturer (case-insensitive), model and serial",
         lambda r: (r["manufacturer"], r["model"], r["serial"]) if r["serial"] else None),
        ("same manufacturer, model, station and display name",
         lambda r: (r["manufacturer"], r["model"], r["station"], r["display_name"])),
    ]
    out, used = [], set()
    for text, keyf in rules:
        groups: dict = defaultdict(list)
        for r in records:
            if r["id"] != r["physical_id"] or r["id"] in used:
                continue
            k = keyf(r)
            if k is not None:
                groups[tuple((x or "").casefold().strip() for x in k)].append(r["id"])
        for ids in groups.values():
            if len(ids) > 1:
                out.append({"record_ids": ids, "rule": text})
                used.update(ids)
    return out


def drl() -> dict:
    # No local DRL set or protocol-to-exam mapping exists yet; nothing is invented here.
    return {"set": None, "ct_ctdivol_mgy": {}, "ct_dlp_mgycm": {}}


# ---------------------------------------------------------------------------- studies

SORTS = {
    "date": Study.study_datetime, "device": Device.display_name, "accession": Study.accession,
    "patient": Study.age_days, "description": Study.study_description,
    "events": Study.n_events, "dlp_total": Study.total_dlp, "ctdivol_max": Study.ctdivol_max,
    "dap_total": Study.total_dap, "n_events": Study.n_events,
    "fluoro_time": Study.total_fluoro_time, "fluoro_dap": Study.total_fluoro_dap,
    "acq_dap": Study.total_acq_dap, "kar_total": Study.total_rp_dose, "psd": Study.psd_mgy,
    "agd_left": Study.agd_left, "agd_right": Study.agd_right,
    "activity": Study.admin_activity_mbq,
}


def _base():
    return (select(Study, Device, Patient)
            .outerjoin(Device, Device.id == Study.device_id)
            .outerjoin(Patient, Patient.id == Study.patient_id))


def studies(session: Session, q: str, sort: str, direction: str, page: int, size: int,
            now: dt.datetime, count=None) -> dict:
    """One page of the study list. ``count(compute)`` may answer the total from a cache: the
    count over every matching study costs more than the page itself."""
    tokens = parse(q)
    conds = conditions(tokens, now, overrides(session))
    compute = lambda: session.scalar(select(func.count(Study.id)).where(*conds))  # noqa: E731
    total = count(compute) if count else compute()
    col = SORTS.get(sort, Study.study_datetime)
    order = desc if direction != "asc" else asc
    rows = session.execute(_base().where(*conds).order_by(order(col), order(Study.id))
                           .limit(size).offset((page - 1) * size)).all()
    protocols = _protocols(session, [s.id for s, _, _ in rows])
    technique = _technique(session, [s.id for s, _, _ in rows])
    flags = study_flags(session, [s.id for s, _, _ in rows])
    names = device_names(session)
    return {
        "total": total,
        "rows": [_study_row(s, d, p, protocols.get(s.id), names, technique.get(s.id),
                            flags.get(s.id, [])) for s, d, p in rows],
        "errors": [{"token": t.key, "error": t.error} for t in tokens if t.error],
    }


def study_flags(session: Session, ids: list[int]) -> dict[int, list[dict]]:
    """Per study, its alerts as list flags: kind "drl" for DRL rules (else the rule's kind) and
    level = severity; the same rows the ``flag:`` query term selects."""
    from ..db.models import Alert, AlertRule
    from ..query import DRL_ALERT_KINDS

    out: dict[int, list[dict]] = defaultdict(list)
    if not ids:
        return out
    q = (select(Alert.study_id, AlertRule.kind, Alert.severity, AlertRule.name)
         .join(AlertRule, AlertRule.id == Alert.rule_id)
         .where(Alert.study_id.in_(ids), Alert.status != "superseded")  # the highest rung only
         .order_by(Alert.study_id, Alert.id))
    for sid, kind, level, name in session.execute(q):
        out[sid].append({"kind": "drl" if kind in DRL_ALERT_KINDS else kind, "level": level,
                         "text": name})
    return out


def _protocols(session: Session, ids: list[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    if not ids:
        return out
    q = (select(Event.study_id, Event.protocol).where(Event.study_id.in_(ids),
                                                      Event.is_localizer.is_(False),
                                                      Event.protocol.is_not(None))
         .order_by(Event.study_id, Event.event_datetime, Event.id))
    for sid, proto in session.execute(q):
        out.setdefault(sid, proto)
    return out


def _technique(session: Session, ids: list[int]) -> dict[int, dict]:
    """Per-study ranges of projection technique (kV, EI, DI) for the list columns."""
    if not ids:
        return {}
    q = (select(Event.study_id, func.max(Event.kvp), func.min(Event.exposure_index),
                func.max(Event.exposure_index), func.min(plausible_di(Event.deviation_index)),
                func.max(plausible_di(Event.deviation_index)))
         .where(Event.study_id.in_(ids)).group_by(Event.study_id))
    return {sid: {"kvp_max": _r(kv, 1), "ei_min": _r(e0, 0), "ei_max": _r(e1, 0),
                  "di_min": _r(d0, 1), "di_max": _r(d1, 1)}
            for sid, kv, e0, e1, d0, d1 in session.execute(q)}


def _patient_summary(s: Study, p: Patient | None) -> dict:
    return {"age": age_years(s.age_days), "age_days": s.age_days,
            "age_precision": str(s.age_precision) if s.age_precision else None,
            "sex": p.sex if p else None, "weight": s.weight_kg,
            "weight_source": str(s.weight_source) if s.weight_source else None,
            "weight_estimated": s.weight_source == SizeSource.estimated_reference,
            "weight_reported": s.weight_reported_kg,
            "pseudo_id": p.pseudo_id if p else None,
            "dispute": {"note": p.dispute_note, "since": p.dispute_at.isoformat(timespec="minutes")}
            if p and p.dispute_at else None,
            # retention.py removed the identifiers: nothing left to show to the pid role
            "identifiers_removed": bool(p and p.patient_id is None and p.legacy_sha256 is None)}


def test_state(s: Study, p: Patient | None) -> dict:
    """Whether the study is a test or phantom one (left out of lists, statistics and alerts),
    and why: ``set`` is the admin's choice for this study (None: follow the patient),
    ``patient`` the patient's flag and ``by`` what set it: ``name`` (the name rules) or
    ``import`` (another source). The stored reason itself is never sent: an imported one
    may quote the name."""
    from ..demographics import PHANTOM_REASON, TEST_REASON

    flagged = bool(p and p.is_test)
    by = (None if not flagged else "name" if p.test_reason in (TEST_REASON, PHANTOM_REASON)
          else "import")
    return {"is": is_test_study(s, p), "set": s.is_test, "patient": flagged, "by": by}


def _study_row(s: Study, d: Device | None, p: Patient | None, protocol: str | None,
               names: dict[int, str], technique: dict | None = None,
               flags: list[dict] | None = None) -> dict:
    tech = technique or {}
    modality = d.modality_override if d and d.modality_override else s.modality
    return {
        "id": s.id, "accession": accession_display(s), "accession_hashed": s.accession_is_hashed,
        "modality": modality, "group": modality_profiles.group_of(modality),
        "modality_original": s.modality,
        "modality_label": modality_label(s.modality, s.total_dlp),
        "date": iso_min(s.study_datetime), "device_id": physical_id(d) if d else None,
        "device_name": names.get(d.id, "—") if d else "—",
        "description": s.study_description or "", "protocol": protocol,
        "patient": _patient_summary(s, p),
        "events": {"spiral": s.n_spiral, "axial": s.n_axial, "localizer": s.n_localizer,
                   "total": s.n_events},
        "ctdivol_max": _r(s.ctdivol_max, 2), "dlp_total": _r(s.total_dlp, 1),
        "dap_total": _r(s.total_dap), "n_events": s.n_events,
        "fluoro_time": _r(s.total_fluoro_time, 1), "fluoro_dap": _r(s.total_fluoro_dap),
        "acq_dap": _r(s.total_acq_dap), "kar_total": _r(s.total_rp_dose),
        "psd": _r(s.psd_mgy, 1), "agd_left": _r(s.agd_left, 2), "agd_right": _r(s.agd_right, 2),
        "activity": _r(s.admin_activity_mbq, 1), **tech, "flags": flags or [],
        "test": is_test_study(s, p),
    }


def _conceptus(session: Session, s: Study, events: list[Event]) -> dict | None:
    """Conceptus dose screening for a pregnant patient (conceptus.py)."""
    from ..conceptus import estimate
    from ..ctdose import study_regions

    region = study_regions(session, [s.id]).get(s.id)
    est = estimate(s, events, region)
    mgy = est["mgy"]
    return {"level": est["level"], "text": est["text"],
            "mgy": None if mgy is None else [round(x, 2) for x in mgy]}


def _centering(session: Session, s: Study) -> dict | None:
    """The patient's position against the CT isocentre (centering.py), when it was measured."""
    if s.modality not in ("CT", "PT"):
        return None
    from ..db.models import CtCentering

    c = session.scalar(select(CtCentering).where(CtCentering.study_id == s.id,
                                                 CtCentering.measured.is_(True)))
    if c is None:
        return None
    return {"vertical_mm": _r(c.offset_y_mm, 1), "lateral_mm": _r(c.offset_x_mm, 1),
            "method": c.method}


def _effective_dose(session: Session, s: Study) -> dict | None:
    """The CT effective dose by the DLP method (ctdose.py), with what it rests on; None for
    other modalities and where no coefficients were entered."""
    if s.modality not in ("CT", "PT"):
        return None
    from ..ctdose import for_study

    est = for_study(session, s.id)
    if est is None or est["msv"] is None:
        return None
    return {"msv": _r(est["msv"], 2), "region": est["region"], "complete": est["complete"],
            "sources": est["sources"],
            "note": "population estimate (DLP × k); not for an individual patient"}


def study(session: Session, study_id: int) -> dict | None:
    row = session.execute(_base().where(Study.id == study_id)).first()
    if row is None:
        return None
    s, d, p = row
    events = list(session.scalars(select(Event).where(Event.study_id == s.id)
                                  .order_by(Event.event_datetime, Event.id)))
    times = [e.event_datetime for e in events if e.event_datetime]
    fluoro = [e for e in events if e.event_type == "fluoro"]
    acq = [e for e in events if e.event_type != "fluoro"]
    planes = {e.plane for e in events if e.plane}
    return {
        "id": s.id, "accession": accession_display(s), "accession_hashed": s.accession_is_hashed,
        "modality": s.modality, "modality_label": modality_label(s.modality, s.total_dlp),
        "description": s.study_description or "", "contrast": s.contrast_mode,
        # read from image headers, the scanner's dose report still expected (devices.py)
        "provisional": s.id in awaiting_dose_report(session, [s.id], dt.datetime.now()),
        "start": iso_min(min(times) if times else s.study_datetime),
        "end": iso_min(max(times) if times else s.study_datetime),
        "device": {"id": physical_id(d) if d else None,
                   "name": device_name(session, d) if d else None,
                   "manufacturer": d.manufacturer if d else None,
                   "model": d.model_name if d else None, "biplane": len(planes) > 1},
        "physician": s.performing_physician, "operator": s.operator_name,
        "requested_procedure": s.requested_procedure, "procedure": s.procedure_name,
        "glandularity_pct": s.glandularity_pct,
        "test_state": test_state(s, p),
        "patient": {**_patient_summary(s, p),
                    "age_display": format_age(s.age_days) if s.age_days is not None else None,
                    "height_cm": round(s.height_m * 100) if s.height_m else None,
                    "weight_kg": s.weight_kg},
        "totals": {
            "dap_gycm2": _r(s.total_dap), "kar_gy": _r(s.total_rp_dose),
            # the DAP meter's correction from the QA register (qa.py); None when it is 1
            "dap_factor": (None if (f := factor_at(session, s.device_id, s.study_datetime)) == 1.0
                           else f),
            "dap_corrected_gycm2": (_r(s.total_dap * f) if s.total_dap is not None and f != 1.0
                                    else None),
            "effective_dose": _effective_dose(session, s),
            "centering": _centering(session, s),
            "conceptus": _conceptus(session, s, events) if s.pregnant else None,
            "fluoro_s": _r(s.total_fluoro_time, 1), "acquisitions": len(acq),
            "fluoro_events": len(fluoro), "frames": None, "peak_skin_mgy": _r(s.psd_mgy, 1),
            "dlp_mgycm": _r(s.total_dlp, 1), "ctdivol_max": _r(s.ctdivol_max, 2),
            "n_events": s.n_events, "activity_mbq": _r(s.admin_activity_mbq, 1),
            "agd_left_mgy": _r(s.agd_left, 2), "agd_right_mgy": _r(s.agd_right, 2),
            # the administration this study shares, counted on that earlier study
            "activity_counted_on": next((x for e in events if (x := (e.extra_json or {})
                                         .get("same_administration_as"))), None),
        },
        "thresholds": fluoro_thresholds(session) if s.modality in ("RF", "XA") else None,
        "alerts": _alerts(session, s.id),
        "his": his_summary(session, s.id),
        "exams": _exams(session, s.id),
        "previous": _previous(session, s) if p else [],
        "events": _effective_doses(session, s, _with_references(
            session, s, events, [_event(i + 1, e) for i, e in enumerate(events)])),
    }


def study_page(session: Session, study_id: int, data_dir) -> dict | None:
    """What the study page shows (`GET /api/studies/{id}`, before the per-user parts), and what
    the summary SR sent to the PACS says (export/summary_sr.py): one source for both."""
    from .. import indications, quality
    from ..imagequality.view import study_block

    out = study(session, study_id)
    if out is None:
        return None
    out["quality"] = quality.study_findings(session, study_id)
    out["image_quality"] = study_block(session, study_id, data_dir)
    out["indication"] = indications.of_study(session, study_id)
    return out


def his_summary(session: Session, study_id: int) -> dict | None:
    """The HIS lookup outcome and the matched request (no patient identifiers)."""
    from ..db.models import HisLookup, StudyRequest

    lk = session.get(HisLookup, study_id)
    if lk is None:
        return None
    d = lk.detail or {}
    r = session.get(StudyRequest, study_id)
    return {
        "status": lk.status, "attempts": lk.attempts, "score": lk.match_score,
        "next_try": iso_min(lk.next_try_at), "checked": iso_min(lk.fetched_at),
        "written": d.get("written") or [], "rejected": d.get("rejected") or [],
        "error": d.get("error"), "skipped": d.get("why"),
        "other_person": bool(d.get("rejected_patient") or d.get("rejected_request")),
        "request": None if r is None else {
            "id": r.request_id, "ordered": iso_min(r.authored_on), "ward": r.ward,
            "requester": r.requester, "priority": r.priority, "procedure": r.procedure,
            "region": r.region, "indication": r.indication, "guideline": r.guideline,
            "prior_imaging": r.prior_imaging, "pregnant": r.pregnant,
            "weight_kg": r.weight_kg, "height_m": r.height_m},
    }


def _alerts(session: Session, study_id: int) -> list[dict]:
    from ..alerts import WINDOW_KINDS, _ladder, _value_limit
    from ..db.models import Alert, AlertRule

    rows = session.execute(select(Alert, AlertRule).join(AlertRule, AlertRule.id == Alert.rule_id)
                           .where(Alert.study_id == study_id).order_by(Alert.id)).all()
    swallowed: dict[tuple, list[str]] = {}  # ladder -> the lower rungs the top alert superseded
    for a, r in rows:
        if a.status == "superseded":
            swallowed.setdefault(_ladder(r), []).append(r.name)
    out = []
    for a, r in rows:
        if a.status == "superseded":
            continue  # shown under the alert that superseded it
        value, limit = _value_limit(a, r)
        out.append({"id": a.id, "level": a.severity, "kind": r.kind, "rule": r.key,
                    "name": r.name, "text": a.message, "status": a.status, "ack_by": a.ack_by,
                    "ack_at": a.ack_at.isoformat(timespec="minutes") if a.ack_at else None,
                    "ack_note": a.ack_note, "value": value, "limit": limit,
                    "note": r.note,  # the rule's rationale: why it alerts, what to check
                    "window_days": r.window_days, "per_patient": r.kind in WINDOW_KINDS,
                    "also": swallowed.get(_ladder(r), []) if _ladder(r) else []})
    return out


# The order the Exam codes panel lists them: the exam, then what it leads to.
_EXAM_ORDER = ("nom-", "ro-insp-", "ro-drl-", "ec-")


def _exams(session: Session, study_id: int) -> list[dict]:
    """Every code of the study: its own (the exam) and those on its exposures (radiography: the
    INSP and DRL codes follow the projection, so they sit on the exposure), each once, with the
    projections it came from and on how many exposures."""
    from ..db.models import Classification, Code, CodeSystem, Event

    rows = session.execute(
        select(CodeSystem.key, CodeSystem.name, Code.code, Code.meaning,
               Classification.event_id, Event.view)
        .join(Code, Code.system_id == CodeSystem.id)
        .join(Classification, Classification.code_id == Code.id)
        .outerjoin(Event, Event.id == Classification.event_id)
        .where(Classification.study_id == study_id)).all()
    out: dict[tuple[str, str], dict] = {}
    for k, n, c, m, eid, view in rows:
        x = out.setdefault((k, c), {"system": k, "system_name": n, "code": c, "meaning": m,
                                    "study": False, "events": set(), "views": set()})
        if eid is None:
            x["study"] = True
        else:
            x["events"].add(eid)
            if view:
                x["views"].add(view)

    def rank(x):
        return (next((i for i, p in enumerate(_EXAM_ORDER) if x["system"].startswith(p)), 9),
                x["system"], x["code"])
    return [{**x, "events": len(x["events"]), "views": sorted(x["views"])}
            for x in sorted(out.values(), key=rank)]


def _with_references(session: Session, s: Study, events: list, rows: list[dict]) -> list[dict]:
    """Per event: its exam code and the DRL that applies to it (CT series: DLP and CTDIvol;
    radiography exposure: the projection's DAP level, which the projection sums up to)."""
    from ..db.models import Classification, Code, CodeSystem
    from ..reference import CTReference

    ids = [e.id for e in events]
    own: dict[int, dict[str, str]] = {}
    for eid, system, code in session.execute(
            select(Classification.event_id, CodeSystem.key, Code.code)
            .join(Code, Code.id == Classification.code_id).join(CodeSystem)
            .where(Classification.event_id.in_(ids or [-1]))):
        own.setdefault(eid, {})[system] = code
    # every code of the event, for the hidden code columns: its own (radiography: per exposure;
    # a CT series of another region), else the study's
    study_level: dict[str, list[str]] = defaultdict(list)
    for system, code in session.execute(
            select(CodeSystem.key, Code.code).join(Code, Code.system_id == CodeSystem.id)
            .join(Classification, Classification.code_id == Code.id)
            .where(Classification.study_id == s.id, Classification.event_id.is_(None))
            .order_by(Code.code)):
        study_level[system].append(code)
    for e, r in zip(events, rows, strict=True):
        r["codes"] = ({k: [v] for k, v in own[e.id].items()} if e.id in own else dict(study_level))
    if s.modality == "CT":
        ref = CTReference(session)
        study_codes = ref.study_codes([s.id]).get(s.id, {})
        for e, r in zip(events, rows, strict=True):
            if e.is_localizer:
                continue
            codes = own.get(e.id) or study_codes
            d = ref.for_series(codes, s.age_days, s.weight_kg)
            r["exam"] = next((codes[k] for k in ref.systems if codes.get(k)),
                             codes.get("ro-drl-ms838-2025"))
            r["drl"] = {"dlp": d["dlp"], "ctdivol": d["ctdivol"], "source": d["source"]}
        return rows
    if s.modality in ("DX", "CR", "MG"):
        from .. import pack
        from ..quality import ADULT_FROM_DAYS, ADULT_LABEL, ADULT_SYSTEM, adult_drl, national_drl
        from ..refcache import band_lookup

        drl = national_drl(session)
        adult = adult_drl(session)
        label = pack.active(session).drl_label or ""
        band = band_lookup(session, pack.strata_scheme(session), "age")(s.age_days)
        from ..classify import FRONTAL_BY_DEFAULT, view_code

        for e, r in zip(events, rows, strict=True):
            codes = own.get(e.id, {})
            r["exam"] = codes.get("nom-rx")
            r["projection"] = view_code(e.view, e.protocol) or (
                "AP" if r["exam"] in FRONTAL_BY_DEFAULT else None)
            nat = codes.get(pack.active(session).drl_system or "")
            value = drl.get((nat, band, "dap")) if nat else None
            src = f"{label} {nat}"
            if value is None and s.age_days is not None and s.age_days >= ADULT_FROM_DAYS:
                # adults, no national DRL: the European adult one (RP 180)
                a_code = codes.get(ADULT_SYSTEM)
                value = adult.get((a_code, "dap")) if a_code else None
                if value:
                    nat, src = a_code, f"{ADULT_LABEL} {a_code}"
            r["drl"] = {"dap": value, "source": {"dap": src} if value else {}, "code": nat}
        _stand_in_di(session, s, events, rows)
    return rows


def _stand_in_di(session: Session, s: Study, events: list[Event], rows: list[dict]) -> None:
    """Fills a missing DI from EI and its target, else GE's DEI (against the centre of its
    protocol limits), else the coarse mAs stand-in (reports/exposure.py), for all of the
    study's exposures at once. An EI with no target configured is marked ``ei_no_target``."""
    from ..reports.exposure import deviation_index, event_indicator, mas_indices

    rest = []
    for e, r in zip(events, rows, strict=True):
        if r.get("deviation_index") is not None:
            continue
        di = deviation_index(None, e.exposure_index, e.target_exposure_index)
        if di is not None:
            r["deviation_index"], r["deviation_index_source"] = _r(di, 2), "calculated"
            continue
        ind = event_indicator(None, e.exposure_index, e.target_exposure_index, e.extra_json)
        if ind and ind["source"] == "ge_dei" and ind["di"] is not None:
            r["deviation_index"], r["deviation_index_source"] = _r(ind["di"], 2), "ge_dei"
            continue
        if ind and ind["source"] == "ei_only":
            r["ei_no_target"] = True
        rest.append((e, r))
    mi = mas_indices(session, s, [e for e, _ in rest])
    for e, r in rest:
        if (m := mi.get(e.id)) is not None:
            r["mas_index"] = {"value": _r(m["value"], 1), "median_mas": _r(m["median_mas"], 2),
                              "n": m["n"], "outlier": m["outlier"]}


def _effective_doses(session: Session, s: Study, rows: list[dict]) -> list[dict]:
    """Per administration: activity x the coefficient the physicist entered for its nuclide
    and radiopharmaceutical (``dozimetrix effective-dose``) at the patient's age. None where
    no coefficient applies (none ship); a repeat of an earlier administration adds nothing."""
    adm = [r for r in rows if "agent" in r]
    if not adm:
        return rows
    from ..effdose import load

    coef = load(session)
    for r in adm:
        c = coef(r["nuclide"] or "", r["agent"] or "", s.age_days) if coef else None
        r["e_msv"] = (_r(r["activity_mbq"] * c, 2)
                      if c is not None and r["activity_mbq"] is not None else None)
        r["e_coefficient"] = c
    return rows


def _event(no: int, e: Event) -> dict:
    return {
        "no": no, "uid": e.event_uid, "time": iso_sec(e.event_datetime),
        "type": e.event_type, "protocol": e.protocol, "plane": e.plane,
        "anatomy": e.anatomy, "laterality": e.laterality, "view": e.view,
        "kvp": _r(e.kvp, 1), "ma": _r(e.ma, 1), "mas": _r(e.mas, 2),
        "exposure_time_s": _r(e.exposure_time_s, 4), "pulse_rate": _r(e.pulse_rate, 1),
        "cu_mm": _r(e.filter_cu_mm, 2), "al_mm": _r(e.filter_al_mm, 2),
        "primary_angle": _r(e.primary_angle, 1), "secondary_angle": _r(e.secondary_angle, 1),
        "field_cm": _r(e.field_w_mm / 10, 1) if e.field_w_mm else None,
        "sid_cm": _r(e.sid_mm / 10, 1) if e.sid_mm else None,
        "dap_gycm2": _r(e.dap, 6),
        "kar_mgy": _r(e.rp_dose * 1000, 3) if e.rp_dose is not None else None,
        "duration_s": _r(e.fluoro_time_s if e.fluoro_time_s is not None else e.exposure_time_s,
                         3),
        "ctdivol": _r(e.ctdivol, 2), "dlp": _r(e.dlp, 1), "phantom_cm": e.ct_phantom_cm,
        "ssde_mgy": _r(e.ssde if e.ssde is not None else e.ssde_calc, 2),
        "ssde_source": "reported" if e.ssde is not None else e.ssde_method,
        # where Dw comes from: the scanner, or an estimate from the topogram (shown as such)
        "dw_source": "reported" if e.wed_mm else "topogram" if e.wed_topo_mm else None,
        "wed_cm": _r((e.wed_mm or e.wed_topo_mm) / 10, 1) if (e.wed_mm or e.wed_topo_mm) else None,
        "dw_refused": (e.wed_topo_method or "")[5:] or None
        if (e.wed_topo_method or "").startswith("none:") else None,
        "scan_length_mm": _r(e.scan_length_mm, 1), "pitch": _r(e.pitch, 3),
        "contrast_agent": ((e.extra_json or {}).get("contrast") or {}).get("agent"),
        "localizer": e.is_localizer, "exposure_index": _r(e.exposure_index, 1),
        "deviation_index": _r(stored_di(e.deviation_index, e.target_exposure_index), 2),
        "agd_mgy": _r(e.agd, 3),
        # mammography
        "esd_mgy": _r(e.esd, 3), "thickness_mm": _r(e.compression_thickness_mm, 0),
        "force_n": _r(e.compression_force_n, 0), "target": e.target_material,
        "filter": e.filter_material,
        # radiopharmaceutical administration (NM/PET): agent in protocol, nuclide in comment
        **({"agent": e.protocol, "nuclide": e.comment,
            "activity_mbq": _r((e.extra_json or {}).get("activity_mbq"), 1),
            "route": (e.extra_json or {}).get("route"),
            "same_administration_as": (e.extra_json or {}).get("same_administration_as")}
           if e.event_type == "radiopharmaceutical" else {}),
    }


def _previous(session: Session, s: Study, weeks: int = 12) -> list[dict]:
    if not s.study_datetime or not s.patient_id:
        return []
    start = s.study_datetime - dt.timedelta(weeks=weeks)
    q = (select(Study).where(Study.patient_id == s.patient_id, Study.id != s.id,
                             and_(Study.study_datetime >= start,
                                  Study.study_datetime <= s.study_datetime))
         .order_by(Study.study_datetime))
    return [{"id": o.id, "accession": accession_display(o), "modality": o.modality,
             "date": o.study_datetime.date().isoformat(), "description": o.study_description,
             "dap_gycm2": _r(o.total_dap), "kar_gy": _r(o.total_rp_dose),
             "fluoro_s": _r(o.total_fluoro_time, 1), "dlp_mgycm": _r(o.total_dlp, 1)}
            for o in session.scalars(q)]


def patient_studies(session: Session, study_id: int, around: int = 50) -> dict | None:
    """The patient's studies, earlier and later, as study-list rows, newest first: the study page's
    overview of the patient's history. A window of up to ``around`` studies on each side of this
    one, so this study is always in its own table; ``total`` counts them all."""
    s = session.get(Study, study_id)
    if s is None:
        return None
    if s.patient_id is None:
        return {"rows": [], "total": 0, "pseudo_id": None}
    order = sorted(session.execute(select(Study.id, Study.study_datetime)
                                   .where(Study.patient_id == s.patient_id)).all(),
                   key=lambda r: (r[1] or dt.datetime.min, r[0]))
    at = next(i for i, (sid, _) in enumerate(order) if sid == s.id)
    ids = [sid for sid, _ in order[max(at - around, 0):at + around + 1]]
    rows = session.execute(_base().where(Study.id.in_(ids))).all()
    rows.sort(key=lambda r: ids.index(r[0].id), reverse=True)
    protocols = _protocols(session, ids)
    technique = _technique(session, ids)
    flags = study_flags(session, ids)
    names = device_names(session)
    out = [{**_study_row(o, d, p, protocols.get(o.id), names, technique.get(o.id),
                         flags.get(o.id, [])), "current": o.id == s.id} for o, d, p in rows]
    return {"rows": out, "total": len(order), "pseudo_id": s.patient.pseudo_id if s.patient else None}


def ct_acquisitions(session: Session, q: str, now: dt.datetime, limit: int = 50000) -> list:
    """Non-localizer CT events of the studies matching q, one row per acquisition. Every
    filter of q applies, as on the statistics panels beside these on the same page: a chart
    must not answer for a wider population than its query says."""
    conds = checked_conditions(q, now, overrides(session))
    phys = physical_ids(session)
    names = device_names(session)
    rows = session.execute(
        select(Event.protocol, Event.ctdivol, Event.dlp, Event.event_datetime,
               Study.device_id, Study.weight_kg, Study.age_days, Study.study_datetime,
               Study.id, Event.id)
        .join(Study, Study.id == Event.study_id)
        .where(Study.modality == "CT", Event.is_localizer.is_(False), *conds)
        .order_by(Study.study_datetime.desc()).limit(limit)).all()
    from ..reference import CTReference

    ref = CTReference(session)
    codes = ref.study_codes(list({r[8] for r in rows}))
    own = ref.event_codes([r[9] for r in rows])  # series of another region than the study
    out = []
    for proto, ctdi, dlp, t, did, w, age, st, sid, eid in rows:
        pid = phys.get(did, did)
        drl = ref.for_series(own.get(eid) or codes.get(sid, {}), age, w)
        out.append({"protocol": proto or "(none)", "device_id": pid,
                    "device": names.get(pid), "ctdivol": _r(ctdi, 2), "dlp": _r(dlp, 1),
                    "weight": w, "age": age_years(age), "time": iso_min(t or st),
                    # the DRL that applies to this series (exam + patient group), or None
                    "drl": {"ctdivol": drl["ctdivol"], "dlp": drl["dlp"],
                            "source": drl["source"]}})
    return out


# per-exposure modalities chart one row per event, the others one row per study
_EVENT_FIELDS = {"dap": (Event.dap, 4), "kvp": (Event.kvp, 1), "mas": (Event.mas, 2),
                 "ei": (Event.exposure_index, 0), "di": (Event.deviation_index, 2),
                 "agd": (Event.agd, 3), "thickness": (Event.compression_thickness_mm, 0)}
_STUDY_FIELDS = {"dap_total": (Study.total_dap, 4), "kar_total": (Study.total_rp_dose, 4),
                 "fluoro_time": (Study.total_fluoro_time, 1), "psd": (Study.psd_mgy, 1),
                 "activity": (Study.admin_activity_mbq, 1)}


class _NationalDRL:
    """National DRLs (OMS 838/2025) in stored units, and the national exam code of each
    exposure (its own classification, else its study's), banded by the national age groups."""

    def __init__(self, session: Session, study_ids: list[int], event_ids: list[int]):
        from ..db.models import (
            Classification,
            Code,
            CodeSystem,
            GroupBand,
            ReferenceSet,
            ReferenceValue,
        )
        from ..drl import QUANTITY

        self.values: dict[tuple, float] = {}
        from .. import pack

        self.label = pack.active(session).drl_label or ""
        set_key = pack.active(session).drl_set
        rs = session.scalar(select(ReferenceSet).filter_by(key=set_key)) if set_key else None
        if rs is not None:
            for rv, code, band in session.execute(
                    select(ReferenceValue, Code.code, GroupBand.key)
                    .join(Code, Code.id == ReferenceValue.exam_code_id)
                    .outerjoin(GroupBand, GroupBand.id == ReferenceValue.band_id)
                    .where(ReferenceValue.set_id == rs.id)):
                factor = QUANTITY.get(rv.quantity, (None, {}))[1].get(rv.unit)
                if factor:
                    self.values[(code, band, rv.quantity)] = rv.value / factor
        self.study: dict[int, str] = {}
        self.event: dict[int, str] = {}
        nat = (select(Classification.study_id, Classification.event_id, Code.code)
               .join(Code, Code.id == Classification.code_id).join(CodeSystem)
               .where(CodeSystem.key == (pack.active(session).drl_system or "")))
        for chunk in range(0, len(study_ids), 5000):
            ids = list(set(study_ids[chunk:chunk + 5000]))
            for sid, eid, code in session.execute(nat.where(Classification.study_id.in_(ids))):
                if eid is None:
                    self.study.setdefault(sid, code)
                else:
                    self.event.setdefault(eid, code)
        from ..refcache import band_lookup

        self.band = band_lookup(session, pack.strata_scheme(session), "age")

    def value(self, study_id: int, event_id: int | None, age_days: int | None,
              quantity: str) -> float | None:
        code = (self.event.get(event_id) if event_id else None) or self.study.get(study_id)
        if code is None:
            return None
        return self.values.get((code, self.band(age_days), quantity)) or \
            self.values.get((code, None, quantity))


class _ExposureDRL:
    """Reference levels stated per exposure (``applies_to`` "exposure"), DAP, by size band of one
    kind (weight in kg, age in months), in stored units: the active pack's set first, then the
    others (RP 185 gives thorax, abdomen and pelvis by weight). The exam is the exposure's own
    code in the set's exam system."""

    _MONTHS = {"d": 1 / 30.4375, "mo": 1.0, "y": 12.0, "kg": 1.0}

    def __init__(self, session: Session, kind: str):
        from .. import pack
        from ..db.models import GroupBand, GroupScheme, ReferenceSet, ReferenceValue
        from ..drl import QUANTITY

        self.session = session
        first = pack.active(session).drl_set
        self.values: dict[tuple, tuple[float, str, int]] = {}
        for rv, rs, gb in session.execute(
                select(ReferenceValue, ReferenceSet, GroupBand)
                .join(ReferenceSet, ReferenceSet.id == ReferenceValue.set_id)
                .join(GroupBand, GroupBand.id == ReferenceValue.band_id)
                .join(GroupScheme, GroupScheme.id == GroupBand.scheme_id)
                .where(ReferenceValue.applies_to == "exposure", ReferenceValue.quantity == "dap",
                       GroupScheme.parameter == kind)):
            factor = QUANTITY.get(rv.quantity, (None, {}))[1].get(rv.unit)
            if not factor:
                continue
            lo = (gb.lower or 0) * self._MONTHS.get(gb.lower_unit or "kg", 1.0)
            hi = None if gb.upper is None else gb.upper * self._MONTHS.get(gb.upper_unit or "kg", 1.0)
            key = (rv.exam_code_id, round(lo, 3), None if hi is None else round(hi, 3))
            rank = 0 if rs.key == first else 1
            if key not in self.values or rank < self.values[key][2]:
                self.values[key] = (rv.value / factor, rs.name, rank)
        self.exam_codes = {k[0] for k in self.values}

    def codes(self, event_ids: list[int]) -> dict[int, set[int]]:
        """The exam codes (of the sets' systems) each exposure is classified with."""
        from ..db.models import Classification

        out: dict[int, set[int]] = {}
        ids = list(set(event_ids))
        for chunk in range(0, len(ids), 5000):
            for eid, code_id in self.session.execute(
                    select(Classification.event_id, Classification.code_id)
                    .where(Classification.event_id.in_(ids[chunk:chunk + 5000]),
                           Classification.code_id.in_(self.exam_codes))):
                out.setdefault(eid, set()).add(code_id)
        return out

    def value(self, codes, lo: float | None, hi: float | None) -> tuple[float, str] | None:
        from ..rxprotocols import INF

        key_lo = round(lo or 0, 3)
        key_hi = None if hi is None or hi == INF else round(hi, 3)
        for code in codes:
            if (v := self.values.get((code, key_lo, key_hi))) is not None:
                return v[0], v[1]
        return None


def rxprotocols_inf() -> float:
    from ..rxprotocols import INF

    return INF  # an open band end ("> 50 kg") is infinity: JSON has no infinity, the rows carry null


def group_rows(session: Session, q: str, now: dt.datetime, group: str,
               limit: int = 50000) -> list:
    """Chart rows of one modality group (the browser chart panels): CT keeps its acquisition
    rows; DX/CR/MG one row per exposure; RF/XA/NM/PT one row per study. Each row carries
    protocol (the series protocol, else the study description), device, weight, age, time
    and the group's metric fields."""
    prof = next((p for p in modality_profiles.PROFILES if p["code"] == group.upper()), None)
    if prof is None:
        raise QueryError(f"unknown modality group {group!r}")
    if prof["code"] == "CT":
        return ct_acquisitions(session, q, now, limit)
    ov = overrides(session)
    conds = checked_conditions(q, now, ov)  # every filter of q (see ct_acquisitions)
    mods = prof["modalities"]
    mod_cond = Study.modality.in_(mods)
    if ov:
        mod_cond = (mod_cond & Study.device_id.not_in(list(ov))) | Study.device_id.in_(
            [d for d, m in ov.items() if m in mods] or [-1])
    per_event = prof["code"] in ("DX", "MG")
    fields = _EVENT_FIELDS if per_event else _STUDY_FIELDS
    factors = Factors(session)  # a DAP is the corrected one (QA register)
    cols = [factors.apply(c) if k in ("dap", "dap_total") else c for k, (c, _) in fields.items()]
    base = [Study.device_id, Study.weight_kg, Study.age_days, Study.study_datetime,
            Study.study_description, Study.weight_source,
            Event.view if per_event else literal(None)]
    if per_event:
        stmt = (select(Study.id, Event.id, *base, Event.protocol, Event.event_datetime, *cols)
                .join(Study, Study.id == Event.study_id))
    else:
        stmt = select(Study.id, Study.id.label("e"), *base, Study.procedure_name,
                      Study.study_datetime.label("t"), *cols)
    rows = session.execute(stmt.where(mod_cond, *conds)
                           .order_by(Study.study_datetime.desc()).limit(limit)).all()
    phys = physical_ids(session)
    names = device_names(session)
    refs = _NationalDRL(session, [r[0] for r in rows], [r[1] for r in rows] if per_event else [])
    quantity = {"DX": ("dap", "dap"), "RF": ("dap_total", "dap"), "XA": ("dap_total", "dap"),
                "NM": ("activity", "activity"), "PT": ("activity", "activity")}.get(prof["code"])
    rx = None
    if prof["code"] == "DX":
        from .. import rxgroup

        d = rxgroup.Describer(session)
        rx = (d, rxgroup.fetch(session, d, [(r[1], r[7 + 2], r[8], r[4], r[3], r[7]) for r in rows]))
    out = []
    for sid, eid, did, w, age, st, desc_, _wsrc, _view, proto, t, *vals in rows:
        pid = phys.get(did, did)
        r = {"protocol": proto or desc_ or "(none)", "device_id": pid, "device": names.get(pid),
             "weight": w, "age": age_years(age), "time": iso_min(t or st), "drl": {}}
        for (k, (_, nd)), v in zip(fields.items(), vals, strict=True):
            r[k] = _r(v, nd)
        if "activity" in r:
            r["activity_kg"] = _r(r["activity"] / w, 2) if r["activity"] and w else None
        if "kar_total" in r and r["kar_total"] is not None:
            r["kar_total"] = _r(r["kar_total"] * 1000, 1)  # Gy → mGy, as the list shows it
        if rx is not None:  # radiography: the same anatomy · projection · band on every device
            g = rx[0].resolve(proto, rx[1][eid])
            if g is not None:
                r.update(anatomy=g.anatomy, projection=g.projection, band=g.label,
                         band_src=g.source, group=g.name, band_kind=g.kind, band_lo=g.lo,
                         band_hi=None if g.hi == rxprotocols_inf() else g.hi)
        if quantity:  # the national DRL of this exposure's / study's exam and age group
            ref = refs.value(sid, eid if per_event else None, age, quantity[1])
            if ref is not None:
                r["drl"] = {quantity[0]: ref, "source": {quantity[0]: refs.label}}
        out.append(r)
    return out


MIN_CELL = 3  # a band with fewer exposures is drawn but flagged: its quartiles say little


def size_bands(session: Session, q: str, now: dt.datetime, device_ids: list[int], kind: str,
               other: str = "hide") -> dict:
    """Radiography DAP per exposure of one or several devices, by size band: for every device, anatomy and
    projection (``rxgroup``: the exposure's exam code, so "Skull" and "Craniu" meet), the
    median and quartiles in each weight band (kind "weight") or age band ("age"). The band
    is the one written in the protocol name; a protocol that states none (the Discovery's
    "CRANIU") gets the patient's own weight or age band, and its cells are marked. Name bands
    outside the scheme (``other``): hidden (default), re-banded from the patient, or kept. Every exam
    has one size type (its name's band, else head = age, the rest = weight) and appears only
    in that view."""
    from .. import rxgroup, rxprotocols, stats

    if kind not in ("weight", "age"):
        raise QueryError("kind must be weight or age")
    if other not in ("hide", "reband", "keep"):
        raise QueryError("other must be hide, reband or keep")
    names = device_names(session)
    phys = physical_ids(session)
    device_ids = list(dict.fromkeys(phys.get(d, d) for d in device_ids))
    if not device_ids or any(d not in names for d in device_ids):
        raise QueryError("unknown device")
    ids = [d for d, p in phys.items() if p in device_ids]
    conds = checked_conditions(q, now, overrides(session))  # every filter narrows the device's
    rows = session.execute(
        select(Event.protocol, Factors(session).apply(Event.dap), Study.id, Event.id,
               Study.age_days, Study.weight_kg,
               Study.weight_source, Event.view, Study.device_id)
        .join(Study, Study.id == Event.study_id)
        .where(Study.device_id.in_(ids), Study.modality.in_(["DX", "CR"]),
               Event.dap.is_not(None), Event.protocol.is_not(None), *conds)).all()
    desc = rxgroup.Describer(session)
    bands_of = rxgroup.fetch(session, desc, [(r[3], r[0], r[7], r[4], r[5], r[6]) for r in rows])
    cells: dict[tuple, dict] = {}
    unparsed: dict[str, int] = {}
    other_kind = hidden = 0
    for proto, dap, sid, eid, age, _w, _wsrc, _view, did in rows:
        b = bands_of[eid]
        if desc.kind_of(b) != kind:
            other_kind += 1  # a weight exam is not charted by age, nor an age exam by weight
            continue
        g = desc.resolve(proto, b, kind, other)
        if g is None:
            unparsed[proto] = unparsed.get(proto, 0) + 1
            continue
        if g.source == "hidden":
            hidden += 1  # a band the ICRP 135 / RP 185 scheme does not have, and the chart hides it
            continue
        band = (g.kind, g.lo, g.hi, g.label) if g.kind != "none" else ("none", None, None, "")
        c = cells.setdefault(((phys.get(did, did), g.anatomy, g.projection), band),
                             {"dap": [], "ref": [], "prefixes": set(), "patient": 0})
        c["dap"].append(dap)
        c["ref"].append((sid, eid, age))
        c["patient"] += g.source == "patient"
        if (p := rxprotocols.parse(proto)) and p.prefix:
            c["prefixes"].add(p.prefix)
    # The reference drawn on a cell is one stated per exposure for that same size band (RP 185:
    # thorax, abdomen and pelvis by weight). A DRL per study, or by age on a weight axis, would
    # put several marks on one band and compare an exposure with a whole study: none is drawn.
    refs = _ExposureDRL(session, kind)
    for c in cells.values():
        c["drl"], c["drl_set"] = [], None
    if refs.values:
        sample = {key: c["ref"][:: max(1, len(c["ref"]) // 8)][:8] for key, c in cells.items()}
        codes = refs.codes([t[1] for ts in sample.values() for t in ts])
        for (sk, band), c in cells.items():
            for _sid, eid, _age in sample[(sk, band)]:
                if (got := refs.value(codes.get(eid, ()), band[1], band[2])) is not None:
                    c["drl"].append(got[0])
                    c["drl_set"] = got[1]
    band_keys = sorted({b for _, b in cells}, key=lambda b: rxprotocols.band_sort_key(b[0], b[1], b[2]))
    bands = [{"key": i, "label": b[3] or "no band", "lo": b[1], "hi": None if b[2] == rxprotocols.INF else b[2]}
             for i, b in enumerate(band_keys)]
    index = {b: i for i, b in enumerate(band_keys)}
    series: dict[tuple, dict] = {}
    for (sk, b), c in cells.items():
        d = stats.describe(c["dap"])
        drl = sorted(c["drl"])
        se = series.setdefault(sk, {"device_id": sk[0], "device": names[sk[0]], "anatomy": sk[1],
                                    "projection": sk[2], "n": 0, "prefixes": set(), "cells": []})
        se["n"] += d["n"]
        se["prefixes"] |= c["prefixes"]
        se["cells"].append({"band": index[b], "n": d["n"], "p25": d["p25"], "median": d["median"],
                            "p75": d["p75"], "drl": drl[len(drl) // 2] if drl else None,
                            "drl_set": c["drl_set"] if drl else None,
                            "thin": d["n"] < MIN_CELL,
                            "source": ("patient" if c["patient"] == d["n"] else
                                       "name" if not c["patient"] else "mixed"),
                            "n_patient": c["patient"]})
    out = sorted(series.values(), key=lambda s: -s["n"])
    for s_ in out:
        s_["prefixes"] = sorted(s_["prefixes"])
        s_["cells"].sort(key=lambda c: c["band"])
    anatomies: dict[str, int] = {}
    for s_ in out:
        anatomies[s_["anatomy"]] = anatomies.get(s_["anatomy"], 0) + s_["n"]
    return {"device": {"id": device_ids[0], "name": names[device_ids[0]]},
            "devices": [{"id": d, "name": names[d]} for d in device_ids], "kind": kind, "bands": bands,
            "anatomies": [{"name": a, "n": n} for a, n in sorted(anatomies.items(), key=lambda kv: -kv[1])],
            "series": out, "n_rows": len(rows), "n_other_kind": other_kind, "n_hidden": hidden, "other": other,
            "n_patient_band": sum(c["patient"] for c in cells.values()),
            "unparsed": sorted(unparsed, key=lambda k: -unparsed[k])[:50]}


def identify(session: Session, study_id: int) -> dict | None:
    row = session.execute(select(Study, Patient).outerjoin(Patient, Patient.id == Study.patient_id)
                          .where(Study.id == study_id)).first()
    if row is None:
        return None
    s, p = row
    return {"study_id": s.id, "accession": s.accession,
            "name": p.name if p else None, "id": p.patient_id if p else None,
            "birth_date": p.birth_date.isoformat() if p and p.birth_date else None}


def dose_statement(session: Session, study_id: int) -> dict | None:
    """What the patient is told in writing with the result (Order 1255/2016 art. 4): who, which
    examination and the dose quantities that apply to it (DAP in mGy·cm², as the pages show it)."""
    row = session.execute(select(Study, Patient).outerjoin(Patient, Patient.id == Study.patient_id)
                          .where(Study.id == study_id)).first()
    if row is None:
        return None
    s, p = row
    esd = session.scalar(select(func.sum(Event.esd)).where(Event.study_id == s.id))
    calc = session.scalar(select(func.sum(Event.esak_calc)).where(Event.study_id == s.id))
    doses: list[dict] = []

    def add(key, label, value, unit, note=None):
        if value is not None:
            doses.append({"key": key, "label": label, "value": value, "unit": unit, "note": note})

    f = factor_at(session, s.device_id, s.study_datetime)  # the DAP meter's calibration
    add("dap", "DAP", s.total_dap * 1000 * f if s.total_dap is not None else None, "mGy·cm²",
        f"corrected × {f:g} (calibration)" if f != 1.0 else None)
    add("esak", "ESAK", esd if esd is not None else calc, "mGy",
        None if esd is not None else "calculated")
    add("rp", "Reference point dose (Ka,r)", s.total_rp_dose * 1000 if s.total_rp_dose is not None
        else None, "mGy")
    add("mgd_right", "MGD right breast", s.agd_right, "mGy")
    add("mgd_left", "MGD left breast", s.agd_left, "mGy")
    add("dlp", "DLP", s.total_dlp, "mGy·cm")
    add("activity", "Administered activity", s.admin_activity_mbq, "MBq")
    dev = session.get(Device, s.device_id) if s.device_id else None
    names = device_names(session)
    return {"study_id": s.id, "accession": s.accession, "modality": s.modality,
            "when": s.study_datetime.isoformat(timespec="minutes") if s.study_datetime else None,
            "exam": s.procedure_name or s.study_description,
            "device": names.get(s.device_id) if dev else None,
            "institution": (dev.institution_name if dev else None),
            "patient": {"name": p.name if p else None, "id": p.patient_id if p else None,
                        "birth_date": p.birth_date.isoformat() if p and p.birth_date else None},
            "doses": doses}


def lookup(session: Session, text: str, limit: int) -> list[dict]:
    t = text.strip()
    if len(t) < 3:
        return []
    if t.upper().startswith("P-"):
        if len(t) < 7:  # at least "P-XXXXX": a shorter prefix matches thousands of patients
            return []
        pids = list(session.scalars(select(Patient.id).where(
            Patient.pseudo_id.startswith(t.upper(), autoescape=True)).limit(limit)))
        cond = Study.patient_id.in_(pids)
    else:
        cond = Study.accession.startswith(t, autoescape=True)
    rows = session.execute(_base().where(cond).order_by(Study.study_datetime.desc())
                           .limit(limit)).all()
    names = device_names(session)
    out = []
    for s, d, _p in rows:
        dose = (f"{s.total_dlp:.0f} mGy·cm" if s.total_dlp else
                f"{s.total_dap * 1000:.3g} mGy·cm²" if s.total_dap and s.total_dap < 0.1 else
                f"{s.total_dap * 1000:.0f} mGy·cm²" if s.total_dap else "")
        out.append({"id": s.id, "accession": accession_display(s), "modality": s.modality,
                    "description": s.study_description, "date": iso_min(s.study_datetime),
                    "device_name": names.get(d.id) if d else None,
                    "dose": dose})
    return out


def stats(session: Session, q: str, now: dt.datetime, metric: str, by: str, system: str | None,
          exam: str | None, age_scheme: str, weight_scheme: str, bins: int,
          min_n: int) -> dict:
    """GET /api/stats – one metric grouped by dimensions over the studies q selects."""
    from .. import stats as st

    tokens = parse(q)
    refuse_errors(tokens)
    conds = conditions(tokens, now, overrides(session))
    if system is None:
        mods = {m.upper() for t in tokens if t.key == "modality" and not t.neg
                for m in t.value.split(",")}
        system = "nom-ct" if mods == {"CT"} else "nom-rx"
    group_by = [g.strip() for g in (by or "").split(",") if g.strip()]
    exams = [e.strip() for e in (exam or "").split(",") if e.strip()] or None
    out = st.compute(session, conds, metric, group_by, system=system, exams=exams,
                     age_scheme=age_scheme, weight_scheme=weight_scheme, bins=bins,
                     min_n=min_n, physical=physical_ids(session), names=device_names(session))
    out["q"] = q
    return out


def drl_compare(session: Session, q: str, now: dt.datetime, set_key: str, by: str,
                min_n: int, estimated: bool = False) -> dict:
    """GET /api/drl/compare – local medians against a reference set."""
    from .. import drl as drl_mod

    conds = checked_conditions(q, now, overrides(session))
    out = drl_mod.compare(session, conds, set_key, by_device=(by == "device"), min_n=min_n,
                          physical=physical_ids(session), names=device_names(session),
                          estimated_weights=estimated)
    out["q"] = q
    return out
