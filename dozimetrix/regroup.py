"""Re-read the headers of CT studies estimated from image headers, and regroup them.

Studies imported before the reconstructions of one scan were recognised (``ingest.merge``)
carry one event per reconstruction: their DLP is counted several times. Their stored
events lack what tells one irradiation from another, so the PACS is asked again: the first
image and the CTDIvol samples of each series, as the Q/R step now reads them, held in
memory and grouped as ``Store`` would.

``dry_run`` writes nothing: one row per study, stored and regrouped. ``validate`` runs the
same header path on studies that have a dose report, to measure the estimate against it.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
import signal
import threading
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .db.models import Event, Study
from .ingest.merge import plan_merge
from .ingest.parse import mark_series_instances, mark_series_last, parse
from .net import qr

log = logging.getLogger("dozimetrix.regroup")


def _range(session_q, start: dt.date, end: dt.date):
    lo = dt.datetime.combine(start, dt.time())
    hi = dt.datetime.combine(end + dt.timedelta(days=1), dt.time())
    return session_q.where(Study.study_datetime >= lo, Study.study_datetime < hi)


# scanners left as they are: the GE Synergy (2011-2013, single-slice, dose estimated from
# the technique) is history, not worth a re-read of its PACS archive
EXCLUDED_MODELS = {"synergy"}


def suspects(session: Session, start: dt.date, end: dt.date) -> list[Study]:
    """Header-only CT studies with two or more non-localizer header series of identical
    technique: reconstructions of one scan, or separate scans (only the headers tell)."""
    from .db.models import Device

    studies = list(session.scalars(_range(select(Study).outerjoin(Device).where(
        Study.modality == "CT", Study.source_kind == "ct_header",
        or_(Device.model_name.is_(None),
            func.lower(Device.model_name).not_in(EXCLUDED_MODELS))), start, end)
        .order_by(Study.study_datetime)))
    out = []
    for st in studies:
        keys = Counter((e.kvp, e.pitch, e.collimation_mm) for e in session.scalars(
            select(Event).where(Event.study_id == st.id))
            if (e.extra_json or {}).get("source") == "header" and e.event_type != "localizer")
        if keys and max(keys.values()) > 1:
            out.append(st)
    return out


def with_report(session: Session, start: dt.date, end: dt.date, limit: int) -> list[Study]:
    """CT studies with a dose report: the reference for ``validate``."""
    return list(session.scalars(_range(select(Study).where(
        Study.modality == "CT", Study.source_kind == "ct_rdsr"), start, end)
        .order_by(Study.study_datetime.desc()).limit(limit)))


def read_headers(node: qr.Node, study_uid: str) -> list[dict]:
    """The study's CT header events as the Q/R step would store them now, grouped."""
    series = [s for s in qr.find_series(node, study_uid)
              if s["modality"] == "CT"][:qr.MAX_CT_SERIES]
    db: list = []
    for s in series:
        sops = qr.numbered(qr.series_image_numbers(node, study_uid, s["uid"]))
        if not sops:
            continue
        picks = qr.sample_images(sops)
        images = qr.fetch_images(node, study_uid, s["uid"], [sops[0], *picks])
        if not images or str(images[0].SOPInstanceUID) != sops[0]:
            continue
        first, along = images[0], [qr.values_of(d) for d in images[1:]]
        mark_series_instances(first, s["instances"] or len(sops))  # as Q/R does
        if along and picks[-1] == sops[-1] and len(along) == len(picks):
            end = along[-1]
            mark_series_last(first, end["z"], end["ctdivol"], end["time"], along)
        elif along:
            mark_series_last(first, samples=along)
        p = parse(first)
        if p.kind != "ct_header":
            continue
        for ev in p.events:
            plan = plan_merge(db, [ev], "ct_header")
            for old, values in plan.update:
                for k, v in values.items():
                    setattr(old, k, v)
            db += [SimpleNamespace(**{"event_datetime": None, "dap": None, "mas": None,
                                      "agd": None, "laterality": None, **e})
                   for e in plan.add]
    return [vars(e) for e in db]


def _how(ev: dict) -> str:
    x = ev.get("extra_json") or {}
    n = len(x.get("reconstructions") or [])
    if n < 2:
        return ""
    return f"{n} recons ({'IEU' if x.get('irradiation_event_uids') else 'fingerprint'})"


@dataclass
class Row:
    study_id: int
    study_uid: str
    accession: str | None
    date: str
    description: str | None
    stored_events: int
    stored_dlp: float | None
    new_events: int | None = None
    new_dlp: float | None = None
    report_dlp: float | None = None  # validate only
    grouped: str = ""
    error: str = ""

    @property
    def change(self) -> float | None:
        if self.stored_dlp and self.new_dlp is not None:
            return self.new_dlp / self.stored_dlp - 1
        return None


@dataclass
class Summary:
    rows: list[Row] = field(default_factory=list)

    def line(self) -> str:
        ok = [r for r in self.rows if not r.error and r.new_dlp is not None]
        stored = sum(r.stored_dlp or 0 for r in ok)
        new = sum(r.new_dlp or 0 for r in ok)
        changed = [r for r in ok if r.new_events is not None and r.new_events < r.stored_events]
        return (f"{len(self.rows)} studies, {len(ok)} read, "
                f"{sum(1 for r in self.rows if r.error)} failed; "
                f"{len(changed)} would lose events; DLP {stored:.0f} -> {new:.0f} mGy.cm"
                + (f" ({new / stored - 1:+.0%})" if stored else ""))


def _row(st: Study, events: list[Event]) -> Row:
    return Row(st.id, st.study_uid, st.accession, st.study_datetime.isoformat(" ", "minutes")
               if st.study_datetime else "", st.study_description,
               sum(1 for e in events if e.event_type != "localizer"), st.total_dlp)


STUDY_DEADLINE_S = 180  # a stalled PACS association once hung a whole run


def _deadline(_signum, _frame):
    raise TimeoutError(f"study not read within {STUDY_DEADLINE_S} s")


_unguarded_warned = False


@contextlib.contextmanager
def _study_deadline():
    """STUDY_DEADLINE_S for the block, by SIGALRM. Only the main thread can set one (the
    CLI); called from any other thread the block runs without a deadline, warned once."""
    global _unguarded_warned
    if threading.current_thread() is not threading.main_thread():
        if not _unguarded_warned:
            log.warning("ct-regroup outside the main thread: no per-study deadline")
            _unguarded_warned = True
        yield
        return
    old = signal.signal(signal.SIGALRM, _deadline)
    signal.alarm(STUDY_DEADLINE_S)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def _read(node: qr.Node, row: Row) -> None:
    try:
        with _study_deadline():
            new = read_headers(node, row.study_uid)
        if not new:
            row.error = "no CT header read"
            return
        real = [e for e in new if e.get("event_type") != "localizer"]
        row.new_events = len(real)
        row.new_dlp = sum(e.get("dlp") or 0 for e in new)
        row.grouped = "; ".join(h for h in (_how(e) for e in real) if h)
    except Exception as e:  # noqa: BLE001 - one study must not stop the run
        log.warning("study %s: %s", row.study_uid, e, exc_info=True)
        row.error = f"{type(e).__name__}: {e}"[:200]


def dry_run(session_factory, node: qr.Node, start: dt.date, end: dt.date,
            progress=print) -> Summary:
    with session_factory() as session:
        todo = [_row(st, list(session.scalars(select(Event).where(Event.study_id == st.id))))
                for st in suspects(session, start, end)]
    progress(f"{len(todo)} suspect studies {start}..{end}")
    out = Summary()
    for i, row in enumerate(todo, 1):
        _read(node, row)
        out.rows.append(row)
        progress(f"[{i}/{len(todo)}] {row.date} {row.accession or ''}: "
                 + (row.error or f"{row.stored_events} -> {row.new_events} events, "
                    f"{row.stored_dlp or 0:.0f} -> {row.new_dlp:.0f}  {row.grouped}"))
    return out


def validate(session_factory, node: qr.Node, start: dt.date, end: dt.date, limit: int,
             progress=print) -> Summary:
    with session_factory() as session:
        todo = []
        for st in with_report(session, start, end, limit):
            events = list(session.scalars(select(Event).where(Event.study_id == st.id)))
            row = _row(st, events)
            row.report_dlp = st.total_dlp
            todo.append(row)
    out = Summary()
    for i, row in enumerate(todo, 1):
        _read(node, row)
        out.rows.append(row)
        if row.error:
            line = row.error
        else:
            vs = f" ({row.change:+.0%})" if row.change is not None else " (no report DLP)"
            line = (f"report {row.report_dlp or 0:.0f}, headers {row.new_dlp:.0f}{vs}, "
                    f"{row.new_events} vs {row.stored_events} events  {row.grouped}")
        progress(f"[{i}/{len(todo)}] {row.date} {row.accession or ''}: {line}")
    return out


CSV_FIELDS = ("study_id", "study_uid", "accession", "date", "description", "stored_events",
              "stored_dlp", "new_events", "new_dlp", "change", "report_dlp", "grouped",
              "error")


def write_csv(summary: Summary, path) -> None:
    import csv

    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CSV_FIELDS)
        for r in summary.rows:
            w.writerow([f"{r.change:.3f}" if k == "change" and r.change is not None else
                        (f"{getattr(r, k):.1f}" if isinstance(getattr(r, k, None), float)
                         else getattr(r, k, "")) for k in CSV_FIELDS])


# ------------------------------------------------------------------------------- apply

RECENT_DAYS = 3  # the Q/R run (every 15 min) still writes these: left alone
REPAIRER = "dozimetrix-regroup"


def _header_events(session: Session, study_id: int) -> list[Event]:
    return [e for e in session.scalars(select(Event).where(Event.study_id == study_id)
                                       .order_by(Event.id))
            if (e.extra_json or {}).get("source") == "header"]


def repaired(events: list[Event]) -> bool:
    """Every header event already carries a reconstruction list: nothing left to regroup."""
    return bool(events) and all("reconstructions" in (e.extra_json or {}) for e in events)


def check_read(stored: list[Event], new: list[dict]) -> str | None:
    """Why the re-read must not replace the stored events (None: it may).

    A partial read (a series the PACS did not answer for, a deadline) would lose dose: every
    stored series must come back, as an event or as one of its reconstructions."""
    if not new:
        return "nothing read"
    back = set()
    for e in new:
        back.add(e.get("event_uid"))
        back |= {m.get("series_uid") for m in (e.get("extra_json") or {})
                 .get("reconstructions") or []}
    missing = [e.event_uid for e in stored if e.event_uid and e.event_uid not in back]
    if missing:
        return f"{len(missing)} stored series not read again"
    if sum(e.dlp or 0 for e in stored) > 0 and not sum(e.get("dlp") or 0 for e in new):
        return "no DLP read where one was stored"
    return None


def _snapshot(e: Event) -> dict:
    from sqlalchemy import inspect

    out = {}
    for c in inspect(Event).columns:
        v = getattr(e, c.key)
        out[c.key] = v.isoformat() if isinstance(v, (dt.datetime, dt.date)) else v
    return out


def _replace(session: Session, study: Study, stored_ids: list[int], new: list[dict],
             backup) -> tuple[float | None, float | None]:
    """Inside the caller's transaction: swap the header events, recompute the study."""
    import json

    from . import classify
    from .db.models import Alert
    from .ingest.store import Helpers, derive, update_study_totals, zero_as_missing

    old = _header_events(session, study.id)
    backup.write(json.dumps({"study_id": study.id, "study_uid": study.study_uid,
                             "total_dlp": study.total_dlp,
                             "events": [_snapshot(e) for e in old]}) + "\n")
    backup.flush()
    before = study.total_dlp
    open_before = {a.id for a in session.scalars(select(Alert).where(
        Alert.study_id == study.id, Alert.status == "open"))}
    for e in old:
        session.delete(e)
    session.flush()
    columns = {c.key for c in Event.__table__.columns} - {"id", "study_id"}
    for ev in new:
        ev = zero_as_missing({k: v for k, v in ev.items() if k in columns})
        session.add(Event(study_id=study.id, **ev))
    session.flush()
    update_study_totals(session, study)
    h = Helpers(session).get()
    classify.run(session, [study.id], classifier=h.classifier)
    derive(session, [study.id], h)  # weights, skin dose, alerts on the new values
    session.flush()
    # an open alert the corrected dose no longer raises is acknowledged with the reason
    # (alerts are never deleted)
    still: set[int] = set()
    if h.evaluator is not None and h.evaluator.rules:
        from .quality import _national_codes

        events = list(session.scalars(select(Event).where(Event.study_id == study.id)))
        national = _national_codes(session, [study.id]).get(study.id, {})
        h.evaluator.prefetch([study])
        still = {a["rule_id"] for a in h.evaluator.check(study, events, national)}
        h.evaluator.prefetch([])
    now = dt.datetime.now()
    for a in session.scalars(select(Alert).where(Alert.id.in_(open_before))):
        if a.rule_id not in still:
            a.status, a.ack_by, a.ack_at = "acknowledged", REPAIRER, now
            a.ack_note = (f"dose recomputed ({before or 0:.0f} -> {study.total_dlp or 0:.0f} "
                          "mGy.cm): the reconstructions of one scan were counted once each; "
                          "the corrected value no longer raises this alert")
    session.flush()
    return before, study.total_dlp


def apply(session_factory, node: qr.Node, start: dt.date, end: dt.date, backup_path,
          limit: int | None = None, progress=print) -> Summary:
    """Replace the header events of the suspect studies by the regrouped ones. PACS reads
    happen outside any transaction; each study is then changed in a short transaction of its
    own, after checking nothing changed meanwhile. Resumable: a repaired study is skipped."""
    end = min(end, dt.date.today() - dt.timedelta(days=RECENT_DAYS))
    with session_factory() as session:
        todo = []
        for st in suspects(session, start, end):
            stored = _header_events(session, st.id)
            if repaired(stored):
                continue
            row = _row(st, list(session.scalars(select(Event).where(Event.study_id == st.id))))
            todo.append((row, [e.id for e in stored]))
            if limit and len(todo) >= limit:
                break
    progress(f"{len(todo)} studies to repair {start}..{end}")
    out = Summary()
    with open(backup_path, "a") as backup:
        for i, (row, stored_ids) in enumerate(todo, 1):
            out.rows.append(row)
            new = _read_new(node, row)
            if new is None:
                progress(f"[{i}/{len(todo)}] {row.date} {row.accession or ''}: skipped, {row.error}")
                continue
            with session_factory() as session, session.begin():
                st = session.scalar(select(Study).where(Study.id == row.study_id)
                                    .with_for_update())
                stored = _header_events(session, row.study_id)
                why = None
                if st is None or st.source_kind != "ct_header":
                    why = "the study changed source (a dose report arrived?)"
                elif [e.id for e in stored] != stored_ids:
                    why = "its events changed while it was read"
                else:
                    why = check_read(stored, new)
                if why:
                    row.error = why
                    progress(f"[{i}/{len(todo)}] {row.date} {row.accession or ''}: skipped, {why}")
                    continue
                before, after = _replace(session, st, stored_ids, new, backup)
                row.new_events = sum(1 for e in new if e.get("event_type") != "localizer")
                row.new_dlp = after
            progress(f"[{i}/{len(todo)}] {row.date} {row.accession or ''}: "
                     f"{row.stored_events} -> {row.new_events} events, "
                     f"{before or 0:.0f} -> {after or 0:.0f}")
    return out


def _read_new(node: qr.Node, row: Row) -> list[dict] | None:
    try:
        with _study_deadline():
            return read_headers(node, row.study_uid)
    except Exception as e:  # noqa: BLE001 - one study must not stop the run
        log.warning("study %s: %s", row.study_uid, e, exc_info=True)
        row.error = f"{type(e).__name__}: {e}"[:200]
        return None
