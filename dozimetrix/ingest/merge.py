"""Which dose source wins: the merge of a parsed object's events into a study's events.

Pure decisions, no session: ``plan_merge`` takes the events a study already has (ORM rows
or anything with the same attributes) and the incoming event dicts, and returns what to
delete, update and add. ``Store`` applies the plan.

The trust order, highest first:

1. a dose report (RDSR) or its OCR'd copy;
2. the scanner's dose page;
3. a CT header estimate, itself ranked by how its DLP was worked out (``DLP_METHOD_RANK``).

Image headers never override a dose report; a dose report replaces the header events of
the study (except the radiopharmaceutical administrations of a PET/CT, which only headers
carry, unless the report is a projection one); a better header estimate updates the old
one in place.

A CT scan reconstructed several times (soft tissue, lung, bone kernels; head and neck
cut from one spiral) gives one series per reconstruction but a single irradiation: the
header events of those series are folded into one (``same_irradiation``), else the dose
would be counted once per reconstruction.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .parse import ct_estimate

# a CT header estimate replaces one ranked lower (same series)
DLP_METHOD_RANK = {"count_x_thickness": 1, "z_extent": 2, "legacy_ge_nctdiw": 3}
DEFAULT_DLP_METHOD = "count_x_thickness"  # header events stored before the method was noted
Z_SLACK_MM = 1.0  # reconstructions of one scan that only adjoin in z
UPGRADED_FIELDS = ("ctdivol", "dlp", "scan_length_mm", "ct_phantom_cm", "extra_json")

HEADER_KINDS = ("header", "ct_header")
PROJECTION_KINDS = ("proj_rdsr", "header")  # deduplicated by exposure signature
REPORT_SOURCES = ("rdsr", "ocr")


def _get(e, k):
    return e.get(k) if isinstance(e, dict) else getattr(e, k, None)


def _extra(e) -> dict:
    return _get(e, "extra_json") or {}


def source(e) -> str | None:
    return _extra(e).get("source")


def signature(e) -> tuple:
    """One exposure, whichever object (copy) it came from."""
    t = _get(e, "event_datetime")
    dap, mas, agd = _get(e, "dap"), _get(e, "mas"), _get(e, "agd")
    return (t.replace(microsecond=0) if t else None,
            round(dap, 9) if dap is not None else None,
            _get(e, "kvp"), round(mas, 3) if mas is not None else None,
            round(agd, 6) if agd is not None else None,
            _get(e, "laterality"))


def _rank(e) -> int:
    return DLP_METHOD_RANK.get(_extra(e).get("dlp_method", DEFAULT_DLP_METHOD), 0)


def improves_header_estimate(kind: str, events: list[dict]) -> bool:
    """A CT header that may improve an estimate stored before: worth reprocessing."""
    return kind == "ct_header" and any(_rank(e) > DLP_METHOD_RANK[DEFAULT_DLP_METHOD]
                                       for e in events)


def already_processed(seen_status: str | None, kind: str, events: list[dict]) -> bool:
    """The object (same SOP Instance UID) was handled before and has nothing new.

    An object ignored before may be usable now (a parser learnt it, e.g. the OCR of a dose
    page): only a second "ignored" verdict is a duplicate. A failed one is retried.
    """
    if seen_status is None:
        return False
    if seen_status == "imported" and improves_header_estimate(kind, events):
        return False
    return seen_status in ("imported", "superseded") or (
        seen_status == "ignored" and kind == "ignored")


@dataclass
class MergePlan:
    superseded: bool = False  # a dose report covers the study: store nothing
    delete: list = field(default_factory=list)  # existing header events a report replaces
    update: list = field(default_factory=list)  # (existing event, {field: value})
    add: list[dict] = field(default_factory=list)
    duplicate_exposures: int = 0
    reconstructions_merged: int = 0  # incoming series folded into an existing irradiation


def plan_merge(existing: list, incoming: list[dict], kind: str,
               normalize=lambda ev: ev) -> MergePlan:
    """Decide how ``incoming`` (one parsed object of ``kind``) merges into ``existing``.

    ``normalize`` is applied to each event before it is added (e.g. zero as missing).
    """
    plan = MergePlan()
    if kind in HEADER_KINDS and any(source(e) in REPORT_SOURCES for e in existing):
        plan.superseded = True
        return plan

    if kind in ("proj_rdsr", "ct_rdsr") or (kind == "dose_page" and incoming):
        plan.delete = [e for e in existing if source(e) == "header"
                       and (kind == "proj_rdsr" or _get(e, "event_type") != "radiopharmaceutical")]
        existing = [e for e in existing if e not in plan.delete]

    if kind == "ct_header":
        by_uid = {_get(e, "event_uid"): e for e in existing if _get(e, "event_uid")}
        for ev in incoming:
            old = by_uid.get(ev.get("event_uid"))
            if old is not None and source(old) == "header" and _rank(ev) > _rank(old):
                plan.update.append((old, {k: ev[k] for k in UPGRADED_FIELDS if k in ev}))
        # another reconstruction of a scan already stored: fold it in, add nothing (a
        # series folded before is replaced by its newer reading)
        folded = []
        for ev in incoming:
            if ev.get("event_uid") in by_uid:
                continue
            old = next((e for e in existing
                        if source(e) == "header" and same_irradiation(e, ev)), None)
            if old is not None:
                plan.update.append((old, fold(old, ev)))
                plan.reconstructions_merged += 1
                folded.append(ev)
        incoming = [ev for ev in incoming if not any(ev is f for f in folded)]

    projection = kind in PROJECTION_KINDS
    uids = {_get(e, "event_uid") for e in existing if _get(e, "event_uid")}
    sigs = {signature(e) for e in existing} if projection else set()
    for ev in incoming:
        ev = normalize(ev)
        if ev.get("event_uid") and ev["event_uid"] in uids:
            continue
        # mammograms carry a glandular dose instead of a DAP
        if projection and (ev.get("dap") is not None or ev.get("agd") is not None) \
                and signature(ev) in sigs:
            plan.duplicate_exposures += 1
            continue
        plan.add.append(ev)
        uids.add(ev.get("event_uid"))
        sigs.add(signature(ev))
    return plan


# ------------------------------------------------------------------- reconstructions


def _members_of(e) -> list[dict]:
    return list(_extra(e).get("reconstructions") or [])


def _overlap(a, b) -> bool:
    """Two [first, last] ranges (numbers, or ISO datetimes) share a point."""
    return bool(a and b) and min(a) <= max(b) and min(b) <= max(a)


def same_irradiation(a, b) -> bool:
    """Two CT header events (series) from one irradiation, i.e. reconstructions of a scan.

    The Irradiation Event UID decides when both carry it. Without it (e.g. Siemens image
    headers) the series must share the frame of reference, the acquisition number (when
    both have one), the scan type, kVp, pitch, collimation and data collection diameter,
    and overlap in z and in acquisition time: the time keeps apart the phases of a
    contrast study, which share everything else. CTDIvol is not compared: with tube current
    modulation it differs image by image. A missing value means "not the same": events
    stored before these were recorded are never folded.
    """
    xa, xb = _extra(a), _extra(b)
    ia, ib = xa.get("irradiation_event_uids"), xb.get("irradiation_event_uids")
    if ia and ib:
        return bool(set(ia) & set(ib))
    if _get(a, "event_type") != _get(b, "event_type") or _get(a, "event_type") == "localizer":
        return False
    fa, fb = xa.get("frame_of_reference_uid"), xb.get("frame_of_reference_uid")
    if not fa or fa != fb:
        return False
    na, nb = xa.get("acquisition_number"), xb.get("acquisition_number")
    if na is not None and nb is not None and na != nb:
        return False
    if _get(a, "kvp") is None or any(_get(a, k) != _get(b, k)
                                     for k in ("kvp", "pitch", "collimation_mm")):
        return False
    if xa.get("data_collection_diameter_mm") != xb.get("data_collection_diameter_mm"):
        return False
    za, zb = xa.get("z_range"), xb.get("z_range")
    za = za and [min(za) - Z_SLACK_MM, max(za) + Z_SLACK_MM]  # adjoining is enough
    return _overlap(za, zb) and _overlap(
        xa.get("acquisition_time_range"), xb.get("acquisition_time_range"))


def fold(old, ev: dict) -> dict:
    """The values of ``old`` (an irradiation) once the reconstruction ``ev`` is added."""
    members = [m for m in _members_of(old) if m["series_uid"] != ev.get("event_uid")]
    members += _members_of(ev)
    xo, xe = _extra(old), _extra(ev)
    est = ct_estimate(members, _get(old, "collimation_mm"), _get(old, "event_type") == "spiral",
                      xo.get("calibration") or xe.get("calibration"))
    zs = [z for x in (xo, xe) for z in (x.get("z_range") or [])]
    ts = [t for x in (xo, xe) for t in (x.get("acquisition_time_range") or [])]
    ieu = sorted(set(xo.get("irradiation_event_uids") or []) |
                 set(xe.get("irradiation_event_uids") or []))
    extra = {**xo,  # a new dict: a JSON column only sees reassignment
             "reconstructions": members,
             "recon_length_mm": est["recon_length_mm"], "overrange_mm": est["overrange_mm"],
             "z_range": [min(zs), max(zs)] if zs else None,
             "acquisition_time_range": [min(ts), max(ts)] if ts else None,
             "irradiation_event_uids": ieu or None}
    return {"ctdivol": est["ctdivol"], "dlp": est["dlp"],
            "scan_length_mm": est["scan_length_mm"], "extra_json": extra}
