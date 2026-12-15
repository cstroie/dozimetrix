"""What the study page shows of image quality (no numpy, no pixels)."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .cache import ImageCache
from .score import LEVELS, MIN_N

SHOWN = ("noise", "noise_mad", "edge_mm", "edge_p90_mm", "edge_anisotropy", "halo", "cnr",
         "range_used", "clip_raw", "clip_black", "clip_white", "unused_frac", "anatomy_frac",
         "field_mm", "spacing_mm", "background", "offset", "noise_by_level", "chest", "noise_lung",
         "below_lungs_mm", "edge_note")


def _r(v, n=4):
    return round(v, n) if isinstance(v, float) else v


def study_block(session: Session, study_id: int, data_dir: Path | str) -> dict | None:
    """The study's scoring state and its images' results; None for a study without DX/CR."""
    from ..db.models import Device, Event, IqRequest, Study
    from ..db.models import ImageQuality as IQ

    st = session.get(Study, study_id)
    if st is None or st.modality not in ("DX", "CR"):
        return None
    dev = session.get(Device, st.device_id) if st.device_id else None
    req = session.scalar(select(IqRequest).where(IqRequest.study_id == study_id)
                         .order_by(IqRequest.id.desc()))
    uids = dict(session.execute(select(Event.id, Event.event_uid)
                                .where(Event.study_id == study_id)).all())
    cache = ImageCache(Path(data_dir) / "imagecache")
    images = []
    for r in session.scalars(select(IQ).where(IQ.study_id == study_id)
                             .order_by(IQ.acquired_at, IQ.id)):
        m = r.metrics or {}
        subs = dict(r.subscores or {})
        overall = subs.pop("_overall", None)
        images.append({
            "id": r.id, "sop": r.sop_instance_uid, "event_uid": uids.get(r.event_id),
            "status": r.status,
            "reason": r.reason, "level": r.level, "label": LEVELS.get(r.level),
            "overall": overall, "subscores": subs, "suggestions": r.suggestions or [],
            "di": r.di, "di_source": r.di_source,
            "di_action": (m.get("score") or {}).get("di_action"),
            "di_confirmed": (m.get("score") or {}).get("di_confirmed"),
            "ei": (m.get("indicator") or {}).get("ei"),
            "ei_rel": (m.get("score") or {}).get("ei_rel"),
            "noise_z": (m.get("score") or {}).get("noise_z"),
            "di_limits": (m.get("indicator") or {}).get("di_limits"),
            "size_class": (m.get("indicator") or {}).get("size_class"),
            "baseline": {"key": ((r.metrics or {}).get("score") or {}).get("baseline")
                         or r.baseline_key, "n": r.baseline_n, "min": MIN_N},
            "measures": {k: _r(m.get(k)) for k in SHOWN if k in m},
            "computed_at": r.computed_at.isoformat(timespec="seconds") if r.computed_at
            else None,
            "preview": cache.path(st.study_uid, r.sop_instance_uid, ".png").is_file(),
            "image": cache.has(st.study_uid, r.sop_instance_uid),
        })
    return {
        "device_enabled": bool(dev and dev.image_quality),
        "request": None if req is None else {
            "status": req.status, "source": req.source, "reason": req.reason,
            "at": (req.finished_at or req.claimed_at or req.created_at).isoformat(
                timespec="seconds") if (req.finished_at or req.claimed_at or req.created_at)
            else None},
        "images": images,
    }


def preview_path(session: Session, study_id: int, iq_id: int, data_dir) -> Path | None:
    from ..db.models import ImageQuality as IQ
    from ..db.models import Study

    r = session.get(IQ, iq_id)
    st = session.get(Study, study_id)
    if r is None or st is None or r.study_id != study_id:
        return None
    p = ImageCache(Path(data_dir) / "imagecache").path(st.study_uid, r.sop_instance_uid, ".png")
    return p if p.is_file() else None


def stamp(session: Session, study_id: int) -> list:
    """For the live study topic: changes when a request or a result changes."""
    from sqlalchemy import func

    from ..db.models import ImageQuality as IQ
    from ..db.models import IqRequest

    req = session.execute(select(IqRequest.id, IqRequest.status).where(
        IqRequest.study_id == study_id).order_by(IqRequest.id.desc()).limit(1)).first()
    res = session.execute(select(func.count(IQ.id), func.max(IQ.computed_at)).where(
        IQ.study_id == study_id)).one()
    return [list(req) if req else None, res[0], res[1]]
