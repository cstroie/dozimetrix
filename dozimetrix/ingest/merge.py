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
"""

from __future__ import annotations

from dataclasses import dataclass, field

# a CT header estimate replaces one ranked lower (same series)
DLP_METHOD_RANK = {"count_x_thickness": 1, "z_extent": 2, "legacy_ge_nctdiw": 3}
DEFAULT_DLP_METHOD = "count_x_thickness"  # header events stored before the method was noted
UPGRADED_FIELDS = ("ctdivol", "dlp", "scan_length_mm", "ct_phantom_cm", "extra_json")

HEADER_KINDS = ("header", "ct_header")
PROJECTION_KINDS = ("proj_rdsr", "header")  # deduplicated by exposure signature
REPORT_SOURCES = ("rdsr", "ocr")


def _get(e, k):
    return e.get(k) if isinstance(e, dict) else getattr(e, k)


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
