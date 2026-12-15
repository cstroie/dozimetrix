"""The image-quality scorer: a process of its own (``dozimetrix iq``), never the import.

Work comes as ``iq_request`` rows (one per study): queued at import for a device with image
quality on, or by an admin's button on the study page. One scorer runs at a time
(``data_dir/iq.lock``); the live receiver starts it when requests wait (``kick``), the button
starts it at once. A request is claimed with a conditional update, so two scorers never take the
same study; one left ``running`` by a crash goes back to ``pending`` after an hour.

For each study: the images in the cache are used; those missing are fetched from the PACS
(C-GET into memory, then cached): for a device whose doses come from image headers they are the
exposures' own SOP Instance UIDs, for one with a dose report every DX/CR image of the study.
An image is matched to its exposure by SOP Instance UID (header exposures), else by Irradiation
Event UID, else by acquisition time and kV.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import logging
import math
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import or_, select, true, update
from sqlalchemy.orm import Session

from . import ALGO_VERSION, CHEST_CODES, LIMB_END_CODES, eligible
from .cache import ImageCache, safe_name

log = logging.getLogger("dozimetrix.iq")
LOCK_NAME = "iq.lock"
SETTLE_S = 120  # an import-queued study waits this long for the rest of its images
STALE_S = 3600


def lock_path(settings) -> Path:
    return Path(settings.data_dir) / LOCK_NAME


def busy(settings) -> bool:
    """A scorer holds the lock."""
    p = lock_path(settings)
    if not p.exists():
        return False
    with open(p, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def spawn(settings, extra: list[str]) -> None:
    """Start ``dozimetrix iq ...`` detached (output to data_dir/jobs.log)."""
    cmd = [sys.executable, "-m", "dozimetrix.cli"]
    if settings.source:
        cmd += ["--config", str(settings.source)]
    cmd += ["iq", *extra]
    if not settings.source:
        cmd += ["--url", settings.database_url]
    logfile = Path(settings.data_dir) / "jobs.log"
    logfile.parent.mkdir(parents=True, exist_ok=True)
    with open(logfile, "ab") as out:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                         stderr=subprocess.STDOUT, start_new_session=True)


def _ready(now: dt.datetime):
    from ..db.models import IqRequest

    return or_(IqRequest.source.in_(("user", "backfill")),
               IqRequest.created_at <= now - dt.timedelta(seconds=SETTLE_S))


def waiting(session: Session, now: dt.datetime | None = None) -> int:
    from ..db.models import IqRequest

    now = now or dt.datetime.now()
    return len(session.scalars(select(IqRequest.id).where(
        IqRequest.status == "pending", _ready(now)).limit(50)).all())


def kick(maker, settings=None) -> bool:
    """Start the scorer when requests are ready and none runs; True when started."""
    from ..config import load_settings

    settings = settings or load_settings()
    with maker() as session:
        if not waiting(session):
            return False
    if busy(settings):
        return False
    spawn(settings, ["--pending"])
    return True


def queue_day(session: Session, device_id: int, day: dt.date, limit: int | None = None,
              by: str | None = None, rescore: bool = False) -> int:
    """Queue the DX/CR studies of a physical device on one day (a backfill: their images are
    fetched from the PACS unless cached); those already scored or waiting are left out, unless
    ``rescore`` (then all, measured again)."""
    from ..db.models import Device, IqRequest, Study
    from ..db.models import ImageQuality as IQ

    ids = [device_id, *session.scalars(select(Device.id).where(
        Device.merged_into_id == device_id))]
    start = dt.datetime.combine(day, dt.time())
    q = (select(Study.id).where(
        Study.device_id.in_(ids), Study.modality.in_(("DX", "CR")),
        Study.study_datetime >= start, Study.study_datetime < start + dt.timedelta(days=1),
        true() if rescore else ~select(IQ.id).where(IQ.study_id == Study.id).exists(),
        ~select(IqRequest.id).where(IqRequest.study_id == Study.id,
                                    IqRequest.status.in_(("pending", "running"))).exists())
         .order_by(Study.study_datetime))
    sids = list(session.scalars(q.limit(limit) if limit else q))
    for sid in sids:
        session.add(IqRequest(study_id=sid, source="user" if rescore else "backfill",
                              status="pending", requested_by=by))
    session.commit()
    return len(sids)


def _recover(session: Session, now: dt.datetime) -> int:
    from ..db.models import IqRequest

    r = session.execute(update(IqRequest).where(
        IqRequest.status == "running",
        IqRequest.claimed_at < now - dt.timedelta(seconds=STALE_S))
        .values(status="pending", claimed_at=None))
    session.commit()
    return r.rowcount or 0


def _claim(session: Session, now: dt.datetime, request_id: int | None = None):
    """The next ready request, now ``running`` (None when there is none)."""
    from ..db.models import IqRequest

    while True:
        q = select(IqRequest.id).where(IqRequest.status == "pending")
        q = q.where(IqRequest.id == request_id) if request_id else \
            q.where(_ready(now)).order_by(IqRequest.id)
        rid = session.scalar(q.limit(1))
        if rid is None:
            return None
        got = session.execute(update(IqRequest).where(
            IqRequest.id == rid, IqRequest.status == "pending")
            .values(status="running", claimed_at=now)).rowcount
        session.commit()
        if got:
            return session.get(IqRequest, rid)
        if request_id:
            return None


def run(maker, settings, study_id: int | None = None, by: str | None = None,
        say: Callable[[str], None] = print) -> dict:
    """Score what waits (or one study, queued now as a user request). Holds the lock."""
    from ..db.models import IqRequest

    lp = lock_path(settings)
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, "a") as lockf:
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            say("another image-quality scorer is running")
            return {"busy": True}
        with contextlib.suppress(OSError):
            os.nice(5)  # behind the import and the web
        cache = ImageCache(Path(settings.data_dir) / "imagecache")
        totals = {"studies": 0, "scored": 0, "failed": 0, "fetched": 0}
        with maker() as session:
            _recover(session, dt.datetime.now())
            only = None
            if study_id is not None:
                only = session.scalar(select(IqRequest.id).where(
                    IqRequest.study_id == study_id, IqRequest.status == "pending")
                    .order_by(IqRequest.id.desc()))
                if only is None:
                    req = IqRequest(study_id=study_id, source="user", status="pending",
                                    requested_by=by)
                    session.add(req)
                    session.commit()
                    only = req.id
            while True:
                req = _claim(session, dt.datetime.now(), only)
                if req is None:
                    break
                try:
                    out = process(session, req.study_id, cache, settings,
                                  rescore=req.source == "user")
                    req.status, req.reason = "done", out.get("reason")
                    for k in ("scored", "failed", "fetched"):
                        totals[k] += out.get(k, 0)
                except Exception as e:  # noqa: BLE001 – one study must not stop the rest
                    session.rollback()
                    log.exception("image quality of study %s failed", req.study_id)
                    req = session.get(IqRequest, req.id)
                    req.status, req.reason = "failed", f"{type(e).__name__}: {e}"[:255]
                req.finished_at = dt.datetime.now()
                session.commit()
                totals["studies"] += 1
                say(f"study {req.study_id}: {req.status}"
                    + (f" ({req.reason})" if req.reason else ""))
                if only:
                    break
            if totals["scored"]:  # baselines grew: images scored before they were big enough
                relevel(session, only_unlevelled=True, say=lambda _m: None)
        return totals


# ------------------------------------------------------------------------- one study


def process(session: Session, study_id: int, cache: ImageCache, settings,
            rescore: bool = False) -> dict:
    """Fetch what is missing, score the study's images; commits per image."""
    from ..db.models import Event, Study
    from ..db.models import ImageQuality as IQ

    st = session.get(Study, study_id)
    if st is None:
        return {"reason": "study gone"}
    events = list(session.scalars(select(Event).where(Event.study_id == st.id)))
    scored = set(session.scalars(select(IQ.sop_instance_uid).where(IQ.study_id == st.id)))
    out = {"scored": 0, "failed": 0, "fetched": 0}
    header = {e.event_uid: e for e in events if (e.extra_json or {}).get("source") == "header"}
    if header:
        want = {uid for uid, e in header.items() if eligible(
            _sop_class(st), e.extra_json or {}) and (rescore or uid not in scored)}
    else:
        want = None  # every DX/CR image the PACS holds for the study
    missing = None if want is None else {u for u in want if not cache.has(st.study_uid, u)}
    if missing is None or missing:
        try:
            out["fetched"] = _fetch(session, st, cache, settings, missing, scored, rescore)
        except Exception as e:  # noqa: BLE001 – score what the cache holds, say why
            out["reason"] = f"PACS: {type(e).__name__}: {e}"[:200]
    want_names = None if want is None else {safe_name(u) for u in want}
    scored_names = {safe_name(u) for u in scored}
    for path in cache.files(st.study_uid):
        name = path.stem
        if want_names is not None and name not in want_names:
            continue
        if not rescore and name in scored_names:
            continue
        status = score_file(session, st, events, path, cache)
        session.commit()
        out["scored" if status == "done" else "failed"] += status != "skipped"
    if not out["scored"] and not out["failed"] and "reason" not in out:
        out["reason"] = "no image to score"
    return out


def _sop_class(st) -> str:
    return "1.2.840.10008.5.1.4.1.1.1" if st.modality == "CR" else "1.2.840.10008.5.1.4.1.1.1.1"


def _fetch(session: Session, st, cache: ImageCache, settings, missing: set[str] | None,
           scored: set[str], rescore: bool) -> int:
    """C-GET the images not cached (``missing``; None: all DX/CR images of the study)."""
    from ..net import nodes, qr

    node, _ = nodes.qr_node(session, settings)
    if node is None:
        raise RuntimeError("no PACS configured")
    plan: dict[str, list[str]] = {}
    for se in qr.find_series(node, st.study_uid):
        if se["modality"] not in ("DX", "CR"):
            continue
        sops = qr.series_images(node, st.study_uid, se["uid"])
        if missing is not None:
            sops = [s for s in sops if s in missing]
        else:
            sops = [s for s in sops if not cache.has(st.study_uid, s)
                    and (rescore or s not in scored)]
        if sops:
            plan[se["uid"]] = sops
    n = 0
    for series_uid, sops in plan.items():
        for ds in qr.fetch_images(node, st.study_uid, series_uid, sops):
            info = {"image_type": list(ds.get("ImageType") or []),
                    "presentation_intent": ds.get("PresentationIntentType")}
            if eligible(str(ds.get("SOPClassUID", "")), info):
                cache.put_dataset(ds, st.study_uid, str(ds.SOPInstanceUID))
                n += 1
    return n


def match_event(ds, events: list):
    """The exposure an image belongs to: its SOP Instance UID (header exposures), its
    Irradiation Event UID, else the nearest acquisition time (within 10 s) with the same kV."""
    sop = str(ds.get("SOPInstanceUID", ""))
    by_uid = {e.event_uid: e for e in events}
    if sop in by_uid:
        return by_uid[sop]
    for u in ds.get("IrradiationEventUID") or []:
        if str(u) in by_uid:
            return by_uid[str(u)]
    from ..ingest.parse import _datetime, parse_dt

    when = parse_dt(str(ds.get("AcquisitionDateTime") or "")) or \
        _datetime(ds.get("AcquisitionDate"), ds.get("AcquisitionTime")) or \
        _datetime(ds.get("ContentDate"), ds.get("ContentTime"))
    if when is None:
        return None
    kv = _f(ds.get("KVP"))
    best, gap = None, 10.0
    for e in events:
        if e.event_datetime is None or (kv and e.kvp and abs(e.kvp - kv) > 1.5):
            continue
        d = abs((e.event_datetime - when).total_seconds())
        if d <= gap:
            best, gap = e, d
    return best


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def keys_for(session: Session, dev: int, ev, band, size_class, exam, describer=None):
    """(fine, coarse) baseline keys, with the exam's size type (weight or age, ICRP 135)."""
    from ..bands import StatsError
    from ..rxgroup import Describer
    from . import score

    try:
        d = describer or Describer(session)
    except StatsError:  # group schemes not seeded: no patient band
        return score.baseline_keys(dev, ev, band, size_class)
    kind = d.kind_for(exam[1] if exam else None) if band is not None else None
    return score.baseline_keys(dev, ev, band, size_class, kind, d.info)


def _exam(session: Session, band) -> tuple | None:
    """(code system, code) of the exposure's exam."""
    if band is None or not band.exam_code_id:
        return None
    from ..db.models import Code, CodeSystem

    row = session.execute(select(CodeSystem.key, Code.code).join(Code, Code.system_id == CodeSystem.id)
                          .where(Code.id == band.exam_code_id)).first()
    return tuple(row) if row is not None else None


def _is_chest(session: Session, band) -> bool:
    """The exposure's exam is a chest radiograph (by Dozimetrix's own exam codes)."""
    return _exam(session, band) in CHEST_CODES


def score_file(session: Session, st, events: list, path: Path, cache: ImageCache) -> str:
    """Measure and score one cached image; its row (and preview) written. done|failed|skipped."""
    import pydicom

    from ..db.models import ExposureBand
    from ..db.models import ImageQuality as IQ
    from ..devices import physical_id
    from . import metrics
    from .indicator import indicator

    ds = pydicom.dcmread(path)
    sop = str(ds.SOPInstanceUID)
    info = {"image_type": list(ds.get("ImageType") or []),
            "presentation_intent": ds.get("PresentationIntentType")}
    if not eligible(str(ds.get("SOPClassUID", "")), info):
        return "skipped"
    row = session.scalar(select(IQ).where(IQ.sop_instance_uid == sop)) or \
        IQ(sop_instance_uid=sop, study_id=st.id, status="running")
    session.add(row)
    ev = match_event(ds, events)
    row.event_id = ev.id if ev is not None else None
    row.series_uid = str(ds.get("SeriesInstanceUID", ""))[:64] or None
    row.algo_version, row.computed_at = ALGO_VERSION, dt.datetime.now()
    row.acquired_at = ev.event_datetime if ev is not None else None
    ind = indicator(ds)
    row.di, row.di_source = ind.get("di"), ind.get("source")
    band = session.get(ExposureBand, ev.id) if ev is not None else None
    dev = st.device_id
    if dev is not None:
        from ..db.models import Device

        d = session.get(Device, dev)
        dev = physical_id(d) if d is not None else dev
    exam = _exam(session, band)
    fine, coarse = keys_for(session, dev or 0, ev, band, ind.get("size_class"), exam)
    try:
        m = metrics.measure(ds, chest=exam in CHEST_CODES)
    except metrics.NotMeasurable as e:
        row.status, row.reason, row.level = "failed", str(e)[:255], None
        row.baseline_key = fine
        return "failed"
    preview = None
    try:
        from .png import preview as render

        preview = render(m)
    except Exception:  # noqa: BLE001 – the numbers matter more than the picture
        log.exception("preview of %s failed", sop)
    if preview:
        cache.put_bytes(preview, st.study_uid, sop, ".png")
    kvp = (ev.kvp if ev is not None else None) or _f(ds.get("KVP"))
    uas = _f(ds.get("ExposureInuAs"))
    mas = (ev.mas if ev is not None else None) or (uas / 1000 if uas else _f(ds.get("Exposure")))
    t_s = (ev.exposure_time_s if ev is not None else None)
    if t_s is None and _f(ds.get("ExposureTime")) is not None:
        t_s = _f(ds.get("ExposureTime")) / 1000
    ctx = {"di": ind.get("di"), "di_limits": ind.get("di_limits"), "di_source": ind.get("source"),
           "clip_raw": m["clip_raw"], "clip_black": m["clip_black"],
           "clip_white": m["clip_white"], "offset": m["offset"],
           "anisotropy": m["edge_anisotropy"], "kvp": kvp, "mas": mas, "time_s": t_s,
           "below_lungs_mm": m["below_lungs_mm"], "touches": m["touches"],
           "limb_end": exam in LIMB_END_CODES, "background": m["background"]}
    if ind.get("di") is None:  # no DI: the EI alone, compared within the baseline
        ctx["ei"] = ind.get("ei") or (ev.exposure_index if ev is not None else None)
    for k in ("noise", "edge_mm", "cnr", "halo", "unused_frac"):
        setattr(row, k, m[k])
    row.clip_frac = m["clip_raw"]
    row.status, row.reason = "done", None
    kept = {k: v for k, v in m.items() if not k.startswith("_")}
    kept["indicator"] = {k: v for k, v in ind.items() if k != "di"}
    kept["ctx"] = ctx
    row.metrics = kept
    session.flush()
    _apply_score(session, row, fine, coarse)
    return "done"


def _apply_score(session: Session, row, fine: str, coarse: str) -> None:
    from . import score

    key, hist = score.pick_baseline(session, fine, coarse, exclude_id=row.id)
    ctx = dict((row.metrics or {}).get("ctx") or {})
    ctx.setdefault("background", (row.metrics or {}).get("background"))  # older contexts lack it
    kvs = [r.kvp for r in hist if r.kvp]
    if ctx.get("kvp") and len(kvs) >= score.MIN_N:
        ctx["kvp_share"] = sum(1 for k in kvs if k < ctx["kvp"]) / len(kvs)
    values = {k: getattr(row, k) for k in ("noise", "edge_mm", "cnr", "halo", "unused_frac")}
    res = score.score(values, ctx, hist)
    # baseline_key is the image's own (fine) key: it decides which baselines the image counts
    # in. The baseline actually used (fine or coarse) is kept with the score.
    row.baseline_key, row.baseline_n = fine, len(hist)
    row.level = res["level"]
    row.subscores = {**res["subscores"], "_overall": res["overall"]}
    row.suggestions = res["suggestions"]
    kept = ("z", "di_action", "di_confirmed", "ei_rel", "noise_z")
    row.metrics = {**(row.metrics or {}), "score": {**{k: res[k] for k in kept}, "baseline": key},
                   "keys": [fine, coarse]}


def rekey(session: Session, say=print) -> int:
    """Compute every image's baseline keys again (the size-band rule changed), before any image
    is scored again, so every baseline is read with the new keys. The number changed."""
    from ..bands import StatsError
    from ..db.models import Device, Event, ExposureBand, Study
    from ..db.models import ImageQuality as IQ
    from ..devices import physical_id
    from ..rxgroup import Describer

    try:
        d = Describer(session)
    except StatsError:
        d = None
    phys: dict[int, int] = {}
    n = 0
    # an image matched to no exposure keeps its keys: nothing to compute them from
    for row in session.scalars(select(IQ).where(IQ.event_id.is_not(None)).order_by(IQ.id)).all():
        ev = session.get(Event, row.event_id)
        band = session.get(ExposureBand, row.event_id)
        dev = session.get(Study, row.study_id).device_id
        if dev is not None and dev not in phys:
            dv = session.get(Device, dev)
            phys[dev] = physical_id(dv) if dv is not None else dev
        size_class = ((row.metrics or {}).get("indicator") or {}).get("size_class")
        fine, coarse = keys_for(session, phys.get(dev, 0) if dev is not None else 0, ev, band,
                                size_class, _exam(session, band), d)
        keys = (row.metrics or {}).get("keys")  # a failed image keeps none
        if row.baseline_key != fine or (keys is not None and keys != [fine, coarse]):
            row.baseline_key = fine
            if row.metrics is not None and "keys" in row.metrics:
                row.metrics = {**row.metrics, "keys": [fine, coarse]}
            n += 1
    session.commit()
    say(f"{n} image(s) given new baseline keys")
    return n


def relevel(session: Session, only_unlevelled: bool = False, say=print) -> int:
    """Score again every done image from its stored measurements (the baselines have grown, or
    the scoring changed); no pixels needed. The number of rows updated."""
    from ..db.models import ImageQuality as IQ

    if not only_unlevelled:
        rekey(session, say)
    q = select(IQ).where(IQ.status == "done")
    if only_unlevelled:
        q = q.where(IQ.level.is_(None))
    n = 0
    for row in session.scalars(q.order_by(IQ.id)).all():
        keys = (row.metrics or {}).get("keys")
        if not keys:
            continue
        _apply_score(session, row, keys[0], keys[1])
        n += 1
        if n % 200 == 0:
            session.commit()
    session.commit()
    say(f"{n} image(s) scored again")
    return n
