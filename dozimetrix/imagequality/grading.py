"""Readers' visual grading of DX/CR images (the reader role): 1-5 plus the defects seen.

* **scale** (one overall judgement of diagnostic quality for the exam's question):
  5 excellent, 4 good, 3 acceptable (diagnostic, with a defect), 2 limited (diagnostic for some
  questions only), 1 not diagnostic (repeat); 0 means **not gradeable** (a test or phantom
  shot, the wrong image, not a clinical exposure): it is kept out of every baseline (score.py)
  and out of the means, and a later grade by the same reader undoes it;
* **blind queue** (``source="queue"``): images the reader has not graded either way; they see
  the image and its exam, projection and size band only (no level, score, exposure index,
  patient or study), drawn across the automatic levels so the order gives nothing away; only
  these grades calibrate the levels and measure the readers' agreement;
* **study page** (``source="study"``): graded with everything in view; kept apart;
* one grade per reader, image and source: grading again replaces it;
* the image is served from the image cache (``cache.py``) while it is there; serving it to a
  reader holds it (and its preview) 14 days, so it can be graded later or by a second reader.
"""

from __future__ import annotations

import random

from sqlalchemy import select
from sqlalchemy.orm import Session

from .cache import ImageCache

GRADES = {5: "Excellent", 4: "Good", 3: "Acceptable", 2: "Limited", 1: "Not diagnostic",
          0: "Not gradeable"}
DEFECTS = {"noise": "Noise / mottle", "under": "Under-exposed", "over": "Over-exposed / burned out",
           "motion": "Motion blur", "positioning": "Positioning / rotation",
           "cutoff": "Anatomy cut off", "collimation": "Collimation too wide",
           "artefact": "Artefact", "processing": "Processing (halo, too sharp or soft)"}
SOURCES = ("queue", "study")


class GradeError(ValueError):
    pass


def save(session: Session, iq_id: int, user_id: int, grade: int, defects: list | None,
         source: str, seconds: float | None = None):
    """Store a reader's grade of an image, replacing their earlier one from the same source."""
    from ..db.models import ImageGrade
    from ..db.models import ImageQuality as IQ

    if not isinstance(grade, int) or isinstance(grade, bool) or grade not in GRADES:
        raise GradeError("the grade is 1 to 5, or 0 for not gradeable")
    if source not in SOURCES:
        raise GradeError("unknown source")
    defects = sorted({d for d in (defects or []) if d in DEFECTS}) if grade else []
    row = session.get(IQ, iq_id)
    if row is None:
        raise LookupError("image not found")
    for old in session.scalars(select(ImageGrade).where(
            ImageGrade.sop_instance_uid == row.sop_instance_uid,
            ImageGrade.user_id == user_id)):
        if (old.criteria or {}).get("source", "study") == source:
            session.delete(old)
    criteria = {"source": source, "defects": defects}
    if isinstance(seconds, (int, float)) and 0 <= seconds < 86400:
        criteria["seconds"] = round(float(seconds), 1)
    g = ImageGrade(sop_instance_uid=row.sop_instance_uid, study_id=row.study_id,
                   user_id=user_id, grade=grade, criteria=criteria)
    session.add(g)
    return row, g


def _graded_by(session: Session, user_id: int, source: str | None = None) -> set[str]:
    from ..db.models import ImageGrade

    rows = session.execute(select(ImageGrade.sop_instance_uid, ImageGrade.criteria)
                           .where(ImageGrade.user_id == user_id)).all()
    return {s for s, c in rows if source is None or (c or {}).get("source", "study") == source}


def candidates(session: Session, user_id: int, cache: ImageCache, device_id: int | None = None,
               skip: set[int] | None = None) -> list[tuple[int, int | None]]:
    """(image id, automatic level) of the scored images this reader has not graded (blind or
    on the study page, where the automatic result was in view), whose image is still cached."""
    from ..db.models import ImageQuality as IQ
    from ..db.models import Study

    done = _graded_by(session, user_id)
    q = (select(IQ.id, IQ.level, IQ.sop_instance_uid, Study.study_uid)
         .join(Study, Study.id == IQ.study_id)
         .where(IQ.status == "done").order_by(IQ.id.desc()).limit(5000))
    if device_id is not None:
        q = q.where(Study.device_id == device_id)
    out = []
    for iid, level, sop, study_uid in session.execute(q):
        if sop in done or (skip and iid in skip):
            continue
        if cache.has(study_uid, sop):
            out.append((iid, level))
    return out


def pick(cands: list[tuple[int, int | None]], rng: random.Random | None = None) -> int | None:
    """One image, drawn level by level: a level (or "no level yet") at random among those
    present, then an image of it at random; so a run of graded images shows every level about
    as often, whatever the mix, and the order says nothing about the automatic level."""
    if not cands:
        return None
    rng = rng or random.SystemRandom()
    by: dict = {}
    for iid, level in cands:
        by.setdefault(level, []).append(iid)
    return rng.choice(by[rng.choice(sorted(by, key=lambda v: (v is None, v or 0)))])


def blind_item(session: Session, iq_id: int) -> dict | None:
    """What the reader sees in the blind queue: the room, exam, projection and size, no more."""
    from .. import devices
    from ..db.models import Device, Event, ExposureBand, Study
    from ..db.models import ImageQuality as IQ

    r = session.get(IQ, iq_id)
    if r is None:
        return None
    st = session.get(Study, r.study_id)
    ev = session.get(Event, r.event_id) if r.event_id else None
    band = session.scalar(select(ExposureBand).where(ExposureBand.event_id == ev.id)) \
        if ev is not None else None
    dev = session.get(Device, st.device_id) if st is not None and st.device_id else None
    ind = (r.metrics or {}).get("indicator") or {}
    size = None
    if band is not None and band.name_kind:
        size = f"{band.name_kind} {band.name_lo:g}–{'' if band.name_hi is None else f'{band.name_hi:g}'}"
    elif band is not None and band.weight_eu:
        size = f"weight {band.weight_eu} kg"
    elif band is not None and band.age_eu:
        size = f"age {band.age_eu}"
    elif ind.get("size_class"):
        size = str(ind["size_class"])
    exam = None
    if band is not None and band.exam_code_id:
        from ..db.models import Code

        c = session.get(Code, band.exam_code_id)
        exam = c.meaning if c is not None else None
    return {"id": r.id, "exam": exam,
            "room": devices.device_name(session, dev) if dev is not None else None,
            "protocol": ev.protocol if ev is not None else None,
            "anatomy": ev.anatomy if ev is not None else None,
            "projection": (band.projection if band is not None and band.projection else None)
            or (ev.view if ev is not None else None),
            "laterality": ev.laterality if ev is not None else None,
            "size": size}


def progress(session: Session, user_id: int) -> dict:
    """How many images this reader graded, blind and on the study page."""
    from ..db.models import ImageGrade

    n = {"queue": 0, "study": 0}
    for c in session.scalars(select(ImageGrade.criteria).where(ImageGrade.user_id == user_id)):
        src = (c or {}).get("source", "study")
        n[src if src in n else "study"] += 1
    return n


def summary(session: Session, sops: list[str], user_id: int | None) -> dict[str, dict]:
    """Per image (SOP UID): the readers' grades (n and mean, not-gradeable left out, blind and
    study page apart) and this user's own grades."""
    from ..db.models import ImageGrade

    out: dict[str, dict] = {}
    if not sops:
        return out
    for g in session.scalars(select(ImageGrade).where(ImageGrade.sop_instance_uid.in_(sops))
                             .order_by(ImageGrade.id)):
        d = out.setdefault(g.sop_instance_uid, {"queue": [], "study": [], "not_gradeable": 0,
                                                "mine": {}})
        src = (g.criteria or {}).get("source", "study")
        if g.grade == 0:
            d["not_gradeable"] += 1
        else:
            d[src if src in SOURCES else "study"].append(g.grade)
        if user_id is not None and g.user_id == user_id:
            d["mine"][src] = {"grade": g.grade, "defects": (g.criteria or {}).get("defects", []),
                              "at": g.created_at.isoformat(timespec="minutes")
                              if g.created_at else None}
    for d in out.values():
        for src in SOURCES:
            v = d.pop(src)
            d[src] = {"n": len(v), "mean": round(sum(v) / len(v), 2) if v else None}
    return out


def pixels(path) -> tuple[bytes, int, int, float | None]:
    """The image as displayed (modality LUT, first VOI, bright = attenuating), as 16-bit
    little-endian values 0..65535 row by row: (bytes, rows, columns, pixel spacing in mm)."""
    import numpy as np
    import pydicom

    from .metrics import display

    ds = pydicom.dcmread(path)
    _, disp, _ = display(ds)
    a = np.round(disp * 65535.0).astype("<u2")
    sp = ds.get("PixelSpacing") or ds.get("ImagerPixelSpacing")
    try:
        spacing = float(sp[0]) if sp else None
    except (TypeError, ValueError, IndexError):
        spacing = None
    return a.tobytes(), int(a.shape[0]), int(a.shape[1]), spacing
