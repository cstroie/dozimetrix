"""Exposure index report (IEC 62494-1): the deviation index (DI) of digital radiography per room
and protocol, to catch dose creep and detector or AEC problems.

DI = 10 · log10(EI / EI_target): 0 is on target, +1 is 26 % more dose than the target, −1 is 20 %
less. The standard's action levels are used: above +3 (twice the target dose or more) the image
is overexposed, below −2 (a third less or worse) it is noisy. A room whose exposures sit
outside them repeatedly is the alert ``device_di`` (alerts.py). The target is the one the
detector reports with each exposure (per protocol, set by the site on the console): this report
shows it per protocol, and flags the protocols whose target is not the same in every exposure.
DI is taken from the DICOM header, else computed from EI and its target.
"""

from __future__ import annotations

import csv
import datetime as dt
import math
from collections import defaultdict
from typing import IO

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ..db.models import Event, ExposureBand, Study
from ..protocols import family
from ..stats import DI_MAX, describe, median, quantile

DI_HIGH, DI_LOW = 3.0, -2.0  # IEC 62494-1 / AAPM TG-116: overexposed above, noisy below


def stored_di(di: float | None, target: float | None) -> float | None:
    """A device's DI, unless it states no target (target 0: Siemens Fluorospot Compact rooms
    send DI 0.0 with target 0 when no target is configured; that is not 'on target'), and
    unless it is a placeholder rather than a measurement (|DI| above DI_MAX, e.g. −21474836.48)."""
    if di is None or (target is not None and target <= 0) or not math.isfinite(di) \
            or abs(di) > DI_MAX:
        return None
    return di


def deviation_index(di: float | None, ei: float | None, target: float | None) -> float | None:
    """The stored DI (when a target is set), else 10·log10(EI / target)."""
    di = stored_di(di, target)
    if di is not None:
        return di
    if ei and target and ei > 0 and target > 0:
        d = 10.0 * math.log10(ei / target)
        return d if abs(d) <= DI_MAX else None
    return None


def outside(di: float) -> bool:
    return di > DI_HIGH or di < DI_LOW


MAS_HISTORY_DAYS, MAS_MIN_N = 365, 20
MAS_OUTLIER = 3.0  # |mAs index| above this flags the exposure (coarse: not a detector dose)


def _same_band(band: ExposureBand):
    """The condition for "in the same size band as ``band``"; None when it has no band."""
    if band.name_kind:
        return and_(ExposureBand.name_kind == band.name_kind, ExposureBand.name_lo == band.name_lo,
                    ExposureBand.name_hi.is_(None) if band.name_hi is None
                    else ExposureBand.name_hi == band.name_hi)
    if band.weight_eu:
        return and_(ExposureBand.name_kind.is_(None), ExposureBand.weight_eu == band.weight_eu)
    if band.age_eu:
        return and_(ExposureBand.name_kind.is_(None), ExposureBand.weight_eu.is_(None),
                    ExposureBand.age_eu == band.age_eu)
    return None


def _band_key(band: ExposureBand) -> tuple:
    return (band.exam_code_id, band.projection, band.name_kind, band.name_lo, band.name_hi,
            None if band.name_kind else band.weight_eu,
            None if band.name_kind or band.weight_eu else band.age_eu)


def mas_indices(session: Session, s: Study, events: list[Event]) -> dict[int, dict]:
    """A coarse DI stand-in for a device that sends no DI and no EI target, per event id of
    ``events`` (exposures of study ``s``): 10·log10 of the exposure's mAs over the median mAs of
    the same device and protocol in the past year, within the exposure's own size band (the one
    its protocol name states, else the patient's weight band, else the age band). The mAs is not
    the detector dose (kV, patient size and the AEC enter), so it only flags outliers. An event
    with no band, or fewer than MAS_MIN_N past exposures besides itself, is left out.

    One query for the bands, then one history query per distinct protocol and band."""
    if s.study_datetime is None:
        return {}
    want = [e for e in events if e.mas and e.mas > 0 and e.protocol and not e.is_localizer]
    if not want:
        return {}
    bands = {b.event_id: b for b in session.scalars(
        select(ExposureBand).where(ExposureBand.event_id.in_([e.id for e in want])))}
    groups: dict[tuple, list[Event]] = defaultdict(list)
    for e in want:
        band = bands.get(e.id)
        if band is not None and _same_band(band) is not None:
            groups[(e.protocol, _band_key(band))].append(e)
    since = s.study_datetime - dt.timedelta(days=MAS_HISTORY_DAYS)
    out: dict[int, dict] = {}
    for (protocol, _key), group in groups.items():
        band = bands[group[0].id]
        hist = session.execute(
            select(Event.id, Event.mas).join(Study, Study.id == Event.study_id)
            .join(ExposureBand, ExposureBand.event_id == Event.id)
            .where(Study.device_id == s.device_id, Event.protocol == protocol, Event.mas > 0,
                   Study.study_datetime >= since, Study.study_datetime <= s.study_datetime,
                   ExposureBand.exam_code_id == band.exam_code_id,
                   ExposureBand.projection == band.projection, _same_band(band))).all()
        for e in group:
            past = [m for i, m in hist if i != e.id]
            if len(past) < MAS_MIN_N:
                continue
            mid = median(past)
            value = 10 * math.log10(e.mas / mid)
            out[e.id] = {"value": value, "median_mas": mid, "n": len(past),
                         "outlier": abs(value) > MAS_OUTLIER}
    return out


def event_indicator(di: float | None, ei: float | None, target: float | None,
                    extra: dict | None) -> dict | None:
    """One exposure's indicator: {"di", "ei", "target", "source"} with source ``iec`` (a DI, or
    EI and a target), ``ge_dei`` (GE's private DEI: DI against the centre of its protocol limits,
    none without limits) or ``ei_only`` (an EI and no target configured); None without any."""
    d = deviation_index(di, ei, target)
    if d is not None:
        return {"di": d, "ei": ei, "target": target if target and target > 0 else None,
                "source": "iec"}
    ge = (extra or {}).get("ge") if isinstance(extra, dict) else None
    if ge and (ge.get("dei") or 0) > 0:
        from ..imagequality.indicator import ge_di

        g = ge_di(ge["dei"], ge.get("dei_limits"))
        return {"di": g.get("di"), "ei": ge["dei"], "target": g.get("dei_target"),
                "source": "ge_dei"}
    if ei and ei > 0:
        return {"di": None, "ei": ei, "target": None, "source": "ei_only"}
    return None


GROUP_MIN_N = 20      # exposures before a group's local reference EI is given
DRIFT_DB = 1.0        # monthly median moving more than this (dB) over the period is flagged
VS_USUAL_DB = 3.0     # without a target: this far from the room's usual (dB) counts as a tail


def _size(band: ExposureBand | None) -> str:
    if band is None:
        return ""
    if band.name_kind:
        return band.name_label or f"{band.name_lo:g}-{'' if band.name_hi is None else f'{band.name_hi:g}'}"
    return band.weight_eu or band.age_eu or ""


def _db(x: float, ref: float) -> float:
    return 10.0 * math.log10(x / ref)


def build(session: Session, conds: list) -> dict:
    """Exposure indicators of digital radiography per room, and per room × protocol family ×
    size band: the DI against the configured target (IEC 62494-1, AAPM TG-116), and, with or
    without a target, the room's own practice (TG-232): its usual EI (the local reference, a
    proposed site target), how consistent it is (spread in dB), its tails and its drift."""
    from ..devices import device_names, physical_ids

    names = device_names(session)
    phys = physical_ids(session)  # a room's merged records count as the room
    rows = session.execute(
        select(Study.device_id, Study.study_datetime, Event.protocol, Event.deviation_index,
               Event.exposure_index, Event.target_exposure_index, Event.extra_json,
               ExposureBand)
        .select_from(Event).join(Study, Study.id == Event.study_id)
        .outerjoin(ExposureBand, ExposureBand.event_id == Event.id)
        .where(Event.is_localizer.is_not(True), Study.modality.in_(("DX", "CR")), *conds)).all()
    cells: dict[tuple, dict] = defaultdict(lambda: {"n": 0, "di": [], "ei": [], "targets": [],
                                                    "src": set(), "month": defaultdict(list)})
    rooms: dict[int, dict] = defaultdict(lambda: {"n": 0, "with": 0, "src": defaultdict(int),
                                                  "targets": defaultdict(set), "di": []})
    for device_id, when, protocol, di, ei, target, extra, band in rows:
        device_id = phys.get(device_id, device_id)
        room = rooms[device_id]
        room["n"] += 1
        ind = event_indicator(di, ei, target, extra)
        if ind is None:
            continue
        room["with"] += 1
        room["src"][ind["source"]] += 1
        fam = family(protocol) or "(no protocol)"
        c = cells[(device_id, fam, _size(band))]
        c["n"] += 1
        c["src"].add(ind["source"])
        if ind["di"] is not None:
            c["di"].append(ind["di"])
            room["di"].append(ind["di"])
        if ind["ei"]:
            c["ei"].append(ind["ei"])
            if when is not None:
                c["month"][when.strftime("%Y-%m")].append(ind["ei"])
        if ind["source"] == "iec" and ind["target"]:
            c["targets"].append(round(ind["target"]))
            room["targets"][fam].add(round(ind["target"]))
    out = []
    for (device_id, protocol, size), c in cells.items():
        v = sorted(c["di"])
        eis = sorted(c["ei"])
        n = c["n"]
        row = {"device": names.get(device_id, f"Device {device_id}"), "device_id": device_id,
               "protocol": protocol, "size": size, "n": n,
               "source": "/".join(sorted(c["src"])), "median_di": None, "p5_di": None,
               "p95_di": None, "above_pct": None, "below_pct": None, "outside_pct": None,
               "target_ei": None, "targets_differ": len(set(c["targets"])) > 1,
               "ei_median": None, "ei_p25": None, "ei_p75": None, "spread_db": None,
               "within1_pct": None, "tail_hi_pct": None,
               "tail_lo_pct": None, "tails_vs": None, "drift_db": None, "drift": False,
               "target_vs_usual_db": None}
        if v:
            hi = sum(x > DI_HIGH for x in v)
            lo = sum(x < DI_LOW for x in v)
            row.update(median_di=round(quantile(v, 0.5), 2), p5_di=round(quantile(v, 0.05), 2),
                       p95_di=round(quantile(v, 0.95), 2),
                       above_pct=round(100.0 * hi / len(v), 1),
                       below_pct=round(100.0 * lo / len(v), 1),
                       outside_pct=round(100.0 * (hi + lo) / len(v), 1))
        if c["targets"]:
            row["target_ei"] = describe(c["targets"]).get("median")
        if len(eis) >= GROUP_MIN_N:
            med = quantile(eis, 0.5)
            rel = [_db(x, med) for x in eis]
            row.update(ei_median=round(med, 1), ei_p25=round(quantile(eis, 0.25), 1),
                       ei_p75=round(quantile(eis, 0.75), 1),
                       spread_db=round(_db(quantile(eis, 0.75), quantile(eis, 0.25)), 2),
                       within1_pct=round(100.0 * sum(abs(x) <= 1 for x in rel) / len(rel), 1))
            if not v:  # no target: the tails are against the room's usual, not TG-116
                row.update(tail_hi_pct=round(100.0 * sum(x > VS_USUAL_DB for x in rel) / len(rel), 1),
                           tail_lo_pct=round(100.0 * sum(x < -VS_USUAL_DB for x in rel) / len(rel), 1),
                           tails_vs="usual")
            else:
                row.update(tail_hi_pct=row["above_pct"], tail_lo_pct=row["below_pct"],
                           tails_vs="target")
            if row["target_ei"] and "iec" in c["src"]:
                row["target_vs_usual_db"] = round(_db(row["target_ei"], med), 2)
            months = sorted((m, median(x)) for m, x in c["month"].items() if len(x) >= 10)
            if len(months) >= 2:
                d = _db(months[-1][1], months[0][1])
                row.update(drift_db=round(d, 2), drift=abs(d) > DRIFT_DB)
        out.append(row)
    out.sort(key=lambda r: (-(r["outside_pct"] or r["tail_hi_pct"] or 0) * (r["n"] >= 10), -r["n"],
                            r["device"]))
    room_rows = []
    for device_id, r in rooms.items():
        if not r["with"] and r["n"] < 20:
            continue
        src = max(r["src"], key=r["src"].get) if r["src"] else None
        targets = set().union(*r["targets"].values()) if r["targets"] else set()
        if src == "ge_dei":
            setup = "ge_limits"
        elif not targets:
            setup = "none" if r["with"] else None
        elif len(targets) == 1 and len(r["targets"]) > 1:
            setup = "single"
        else:
            setup = "protocol"
        mine = [x for x in out if x["device_id"] == device_id]
        dis = r["di"]
        room_rows.append({
            "device": names.get(device_id, f"Device {device_id}"), "exposures": r["n"],
            "with_indicator": r["with"], "source": src, "target_setup": setup,
            "single_target": next(iter(targets)) if setup == "single" else None,
            "with_di": len(dis), "median_di": round(median(dis), 2) if dis else None,
            "outside_pct": round(100.0 * sum(outside(x) for x in dis) / len(dis), 1)
            if dis else None,
            "drifting": sum(1 for x in mine if x["drift"])})
    room_rows.sort(key=lambda x: -x["exposures"])
    di_rows = [r for r in out if r["outside_pct"] is not None]
    n = sum(r["n"] for r in di_rows)
    n_out = sum(round(r["outside_pct"] * r["n"] / 100) for r in di_rows)
    return {"exposures": n, "outside": n_out, "high": DI_HIGH, "low": DI_LOW,
            "group_min_n": GROUP_MIN_N, "vs_usual_db": VS_USUAL_DB, "drift_db": DRIFT_DB,
            "rooms": room_rows, "rows": out}


def _sig2(x: float) -> float:
    """Two significant figures: a target to type on a console, not a statistic."""
    return float(f"{x:.2g}")


def write_targets_csv(rep: dict, target: IO[bytes]) -> None:
    """Proposed site targets (AAPM TG-232): per room, exam (protocol family) and size band with
    enough exposures, the usual EI as the starting target, beside the configured one. A
    starting point for the physicist and the vendor's applications specialist: lower it where
    the images are better than needed (image-quality scores, readers' grades)."""
    import io

    setup = {r["device"]: r["target_setup"] for r in rep.get("rooms", [])}
    text = io.TextIOWrapper(target, encoding="utf-8-sig", newline="", write_through=True)
    w = csv.writer(text)
    w.writerow(["room", "protocol", "size_band", "indicator", "exposures", "usual_ei",
                "ei_p25", "ei_p75", "spread_db", "within_1db_pct", "current_target",
                "current_vs_usual_db", "proposed_target", "note"])
    for r in sorted(rep["rows"], key=lambda x: (x["device"], x["protocol"], x["size"])):
        if r["ei_median"] is None:
            continue
        ge = "ge_dei" in r["source"]
        if ge:
            note = "GE DEI: centre the protocol's DEI limits on it"
        elif setup.get(r["device"]) == "single":
            note = "current target is one value for every protocol (factory default?)"
        elif r["target_ei"] is None:
            note = "no target configured"
        elif abs(r["target_vs_usual_db"] or 0) > 1:
            note = "current target far from practice: check the images before moving either"
        else:
            note = ""
        if r["spread_db"] is not None and r["spread_db"] > 3:
            note = (note + "; " if note else "") + "wide spread: make the technique consistent first"
        w.writerow([r["device"], r["protocol"], r["size"], r["source"], r["n"], r["ei_median"],
                    r["ei_p25"], r["ei_p75"], r["spread_db"], r["within1_pct"], r["target_ei"],
                    r["target_vs_usual_db"], _sig2(r["ei_median"]), note])
    text.detach()


def write_csv(rep: dict, target: IO[bytes]) -> None:
    import io

    text = io.TextIOWrapper(target, encoding="utf-8-sig", newline="", write_through=True)
    w = csv.writer(text)
    w.writerow(["room", "protocol", "size_band", "exposures", "indicator", "median_di", "p5_di",
                "p95_di", f"above_{rep['high']:g}_pct", f"below_{rep['low']:g}_pct",
                "outside_pct", "target_ei", "targets_differ", "usual_ei", "spread_db",
                "within_1db_pct", "tail_high_pct", "tail_low_pct", "tails_against",
                "target_vs_usual_db", "drift_db"])
    for r in rep["rows"]:
        w.writerow([r["device"], r["protocol"], r["size"], r["n"], r["source"], r["median_di"],
                    r["p5_di"], r["p95_di"], r["above_pct"], r["below_pct"], r["outside_pct"],
                    r["target_ei"], "yes" if r["targets_differ"] else "", r["ei_median"],
                    r["spread_db"], r["within1_pct"], r["tail_hi_pct"], r["tail_lo_pct"],
                    r["tails_vs"], r["target_vs_usual_db"], r["drift_db"]])
    text.detach()
