"""Exam classification review: coverage, unclassified texts, human decisions."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from functools import lru_cache

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session, aliased

from . import classify, settings_keys
from .db.models import (
    AppSetting,
    Classification,
    ClassificationStatus,
    Code,
    CodeMapping,
    CodeSystem,
    Device,
    Event,
    Study,
)

FAMILIES = classify.FAMILY_MODALITIES


def coded_families(session: Session) -> list[str]:
    """The families this installation classifies into a code list (core nomenclator: rx, rf,
    ct; a country pack may add others)."""
    from . import pack

    pack.active(session)
    nom = classify.nomenclator()
    return [f for f in FAMILIES if f in nom]
FIELDS = {"protocol", "anatomy", "study_description", "procedure_name", "requested_procedure"}


class ReviewError(ValueError):
    pass


def _local(q):
    return q.join(Device, Device.id == Study.device_id).where(Device.is_local.is_(True))


def summary(session: Session) -> list[dict]:
    """Per family: local studies, how many have a study-level exam code."""
    out = []
    c = aliased(Classification)
    for fam, mods in FAMILIES.items():
        total = session.scalar(_local(select(func.count()).select_from(Study))
                               .where(Study.modality.in_(mods))) or 0
        done = session.scalar(
            _local(select(func.count(func.distinct(Study.id))).select_from(Study))
            .join(c, and_(c.study_id == Study.id, c.event_id.is_(None)))
            .where(Study.modality.in_(mods))) or 0
        out.append({"family": fam, "modalities": mods, "studies": total, "classified": done,
                    "share": round(done / total, 4) if total else None})
    return out


def unclassified(session: Session, family: str, limit: int = 100) -> list[dict]:
    """Most frequent unclassified texts on local devices.

    Radiography is per exposure (protocol / anatomy / description), CT and fluoroscopy per
    study (description / procedure)."""
    if family not in FAMILIES:
        raise ReviewError(f"unknown family {family!r}")
    mods = FAMILIES[family]
    c = aliased(Classification)
    if family == "rx":
        q = (select(Event.protocol, Event.anatomy, Study.study_description,
                    func.count().label("n"), func.count(func.distinct(Study.id)).label("ns"))
             .join(Study, Study.id == Event.study_id)
             .outerjoin(c, c.event_id == Event.id))
        q = (_local(q).where(Study.modality.in_(mods), c.id.is_(None))
             .group_by(Event.protocol, Event.anatomy, Study.study_description))
        rows = session.execute(q.order_by(func.count().desc()).limit(limit * 3))
        merged: dict[tuple, dict] = {}
        for p, a, d, n, ns in rows:  # group on normalised text: case/spacing variants fold
            key = (classify.normalise(p), classify.normalise(a), classify.normalise(d))
            item = merged.setdefault(key, {"texts": {"protocol": p, "anatomy": a,
                                                     "study_description": d},
                                           "exposures": 0, "studies": 0})
            item["exposures"] += n
            item["studies"] += ns
        items = sorted(merged.values(), key=lambda x: -x["exposures"])[:limit]
    else:
        q = (select(Study.study_description, Study.procedure_name, func.count().label("n"))
             .outerjoin(c, and_(c.study_id == Study.id, c.event_id.is_(None))))
        q = (_local(q).where(Study.modality.in_(mods), c.id.is_(None))
             .group_by(Study.study_description, Study.procedure_name))
        items = [{"texts": {"study_description": d, "procedure_name": p}, "studies": n}
                 for d, p, n in session.execute(q.order_by(func.count().desc()).limit(limit))]
    return items


def _system(family: str) -> str:
    system = classify.nomenclator().get(family)
    if system is None:
        raise ReviewError(f"this installation has no code list for {family!r} exams")
    return system


def _leads_to() -> dict[tuple[str, str], list[str]]:
    from . import pack

    return _leads_to_of(pack.current().key)


@lru_cache(maxsize=4)
def _leads_to_of(pack_key: str) -> dict[tuple[str, str], list[str]]:
    """(system, code) -> the crosswalk targets, as "system: code (views)"."""
    from . import pack

    out: dict[tuple[str, str], list[str]] = defaultdict(list)
    for r in pack.read_csv("crosswalk.csv", pack_key):
        views = "" if r["views"] in ("", "*") else f" ({r['views'].replace('|', '/')})"
        out[(r["from_system"], r["from_code"])].append(f"{r['to_system']}: {r['to_code']}{views}")
    return out


def audit(session: Session, family: str, limit: int = 500) -> list[dict]:
    """Every local text that got an exam code, with the code, how many studies (radiography:
    exposures) it covers and whether a rule or a person decided; the most frequent first. A text
    that went to more than one code is marked: the place to look first (or another field
    decided: radiography falls back to the study description, CT and fluoroscopy to the series
    protocols, which is how a study with no description gets its code).

    Radiography per exposure (protocol / anatomy), the others per study (description /
    procedure), as on the review page."""
    if family not in FAMILIES:
        raise ReviewError(f"unknown family {family!r}")
    mods = FAMILIES[family]
    system = _system(family)
    meta = {cid: (c, m) for cid, c, m in session.execute(
        select(Code.id, Code.code, Code.meaning).join(CodeSystem, CodeSystem.id == Code.system_id)
        .where(CodeSystem.key == system))}
    human = func.sum(case((Classification.mapping_id.is_not(None), 1), else_=0))
    # code ids first and local studies as a subquery: 9 s over a million exposures (joining
    # the code table and counting distinct studies took 100 s)
    local = _local(select(Study.id)).where(Study.modality.in_(mods))
    if family == "rx":
        fields = ("protocol", "anatomy")
        a, b = Event.protocol, Event.anatomy
        q = (select(a, b, Classification.code_id, func.count(), human).select_from(Classification)
             .join(Event, Event.id == Classification.event_id))
    else:
        fields = ("study_description", "procedure_name")
        a, b = Study.study_description, Study.procedure_name
        q = (select(a, b, Classification.code_id, func.count(), human).select_from(Classification)
             .join(Study, Study.id == Classification.study_id)
             .where(Classification.event_id.is_(None)))
    q = (q.where(Classification.code_id.in_(list(meta) or [-1]), Classification.study_id.in_(local))
         .group_by(a, b, Classification.code_id))
    merged: dict[tuple, dict] = {}
    for ta, tb, cid, n, nh in session.execute(q):
        code, meaning = meta[cid]
        key = (classify.normalise(ta), classify.normalise(tb), code)
        it = merged.setdefault(key, {"texts": {fields[0]: ta, fields[1]: tb}, "code": code,
                                     "meaning": meaning, "count": 0, "human": 0})
        it["count"] += n
        it["human"] += int(nh or 0)
    codes_per_text: dict[tuple, set] = defaultdict(set)
    for (a, b, code) in merged:
        codes_per_text[(a, b)].add(code)
    leads = _leads_to()
    items = sorted(merged.items(), key=lambda kv: -kv[1]["count"])[:limit]
    return [{**it, "unit": "exposures" if family == "rx" else "studies",
             "source": "person" if it["human"] == it["count"] else "rule" if not it["human"] else "both",
             "other_codes": sorted(codes_per_text[(k[0], k[1])] - {it["code"]}),
             "leads_to": leads.get((system, it["code"]), [])}
            for k, it in items]


def codes(session: Session, system: str) -> list[dict]:
    rows = session.execute(
        select(Code.code, Code.meaning, Code.chapter, Code.modality).join(Code.system)
        .where(CodeSystem.key == system).order_by(Code.sort_order, Code.code))
    out = [{"code": c, "meaning": m, "chapter": ch, "modality": mo} for c, m, ch, mo in rows]
    if not out:
        raise ReviewError(f"unknown code system {system!r}")
    return out


def mappings(session: Session) -> list[dict]:
    rows = session.execute(
        select(CodeMapping, Code.code, Code.meaning, CodeSystem.key)
        .join(Code, Code.id == CodeMapping.code_id).join(CodeSystem)
        .where(CodeMapping.status == ClassificationStatus.confirmed)
        .order_by(CodeMapping.modality, CodeMapping.match_field, CodeMapping.match_value))
    return [{"id": m.id, "family": m.modality, "field": m.match_field,
             "text": m.match_value.strip(), "system": sys, "code": code, "meaning": meaning,
             "updated_at": m.updated_at.isoformat(timespec="seconds") if m.updated_at else None}
            for m, code, meaning, sys in rows]


# ---------------------------------------------------------------------------- stored results
# Counting what is classified (610k radiography studies) takes 6 s and finding the unclassified
# texts 5 s, so the page reads them from app_setting; the nightly maintenance refreshes them
# (``refresh``) and a decision edits the stored list at once (``decide``). Older than MAX_AGE
# or missing: computed on the spot and stored.

SUMMARY_KEY = settings_keys.REVIEW_SUMMARY
TODO_KEY = settings_keys.REVIEW_TODO_PREFIX  # + family
AUDIT_KEY = settings_keys.REVIEW_AUDIT_PREFIX  # + family
MAX_AGE = dt.timedelta(hours=12)
STORE_LIMIT = 500  # the most the endpoint serves


def _now() -> dt.datetime:
    return dt.datetime.now()


def _stored(session: Session, key: str) -> dict | None:
    row = session.get(AppSetting, key)
    v = row.value if row else None
    if not v or "at" not in v:
        return None
    return v if _now() - dt.datetime.fromisoformat(v["at"]) < MAX_AGE else None


def _save(session: Session, key: str, value: dict) -> None:
    row = session.get(AppSetting, key) or AppSetting(key=key)
    row.value = value
    session.add(row)


def refresh_summary(session: Session) -> list[dict]:
    at = _now().isoformat(timespec="seconds")
    rows = [{**r, "counted_at": at} for r in summary(session)]
    _save(session, SUMMARY_KEY, {"at": at, "rows": rows})
    return rows


def refresh_todo(session: Session, family: str) -> list[dict]:
    items = unclassified(session, family, STORE_LIMIT)
    _save(session, TODO_KEY + family, {"at": _now().isoformat(timespec="seconds"), "items": items})
    return items


def refresh_audit(session: Session, family: str) -> list[dict]:
    items = audit(session, family, STORE_LIMIT)
    _save(session, AUDIT_KEY + family, {"at": _now().isoformat(timespec="seconds"), "items": items})
    return items


def cached_audit(session: Session, family: str, limit: int = STORE_LIMIT) -> dict:
    if family not in FAMILIES:
        raise ReviewError(f"unknown family {family!r}")
    v = _stored(session, AUDIT_KEY + family)
    if not v:
        refresh_audit(session, family)
        v = _stored(session, AUDIT_KEY + family)
    return {"counted_at": v["at"], "items": v["items"][:limit]}


def refresh(session: Session) -> dict:
    """Recount everything the review page shows (the nightly maintenance)."""
    refresh_summary(session)
    fams = coded_families(session)
    for fam in fams:
        refresh_audit(session, fam)
    return {"families": {fam: len(refresh_todo(session, fam)) for fam in fams}}


def cached_summary(session: Session) -> list[dict]:
    v = _stored(session, SUMMARY_KEY)
    return v["rows"] if v else refresh_summary(session)


def cached_unclassified(session: Session, family: str, limit: int = 100) -> list[dict]:
    if family not in FAMILIES:
        raise ReviewError(f"unknown family {family!r}")
    v = _stored(session, TODO_KEY + family)
    items = v["items"] if v else refresh_todo(session, family)
    return items[:limit]


def _forget(session: Session, family: str, field: str, text: str, decided: bool) -> None:
    """After a decision: the stored list of the family loses the items with this text (they are
    classified now); clearing a decision can make texts unclassified again: recount then."""
    row = session.get(AppSetting, TODO_KEY + family)
    if row is None or not row.value:
        return
    if not decided:
        session.delete(row)
        session.flush()
        return
    key = classify.normalise(text)
    items = [it for it in row.value.get("items", [])
             if classify.normalise((it.get("texts") or {}).get(field)) != key]
    row.value = {**row.value, "items": items}


def decide(session: Session, family: str, field: str, text: str, code: str | None) -> dict:
    """Map one text to a nomenclator code (or clear the decision) and reclassify."""
    if family not in FAMILIES:
        raise ReviewError(f"unknown family {family!r}")
    if field not in FIELDS:
        raise ReviewError(f"unknown field {field!r}")
    if not classify.normalise(text):
        raise ReviewError("empty text")
    target = None
    if code:
        system = _system(family)
        target = session.scalar(select(Code).join(Code.system)
                                .where(CodeSystem.key == system, Code.code == code))
        if target is None:
            raise ReviewError(f"{code!r} is not a code of {system}")
    classify.set_mapping(session, family, field, text, target)
    ids = classify.studies_with_text(session, family, field, text)
    stats = classify.run(session, ids) if ids else {}
    _forget(session, family, field, text, bool(code))
    stale = session.get(AppSetting, AUDIT_KEY + family)  # recounted on the next visit
    if stale is not None:
        session.delete(stale)
        session.flush()
    return {"family": family, "field": field, "text": text, "code": code,
            "studies_reclassified": len(ids),
            "classified": stats.get("classified", 0) if stats else 0}
