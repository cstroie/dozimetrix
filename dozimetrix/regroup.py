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

import datetime as dt
import logging
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace

from sqlalchemy import select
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


def suspects(session: Session, start: dt.date, end: dt.date) -> list[Study]:
    """Header-only CT studies with two or more non-localizer header series of identical
    technique: reconstructions of one scan, or separate scans (only the headers tell)."""
    studies = list(session.scalars(_range(select(Study).where(
        Study.modality == "CT", Study.source_kind == "ct_header"), start, end)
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
        sops = qr.series_images(node, study_uid, s["uid"])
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


def _read(node: qr.Node, row: Row) -> None:
    import signal

    old = signal.signal(signal.SIGALRM, _deadline)
    signal.alarm(STUDY_DEADLINE_S)
    try:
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
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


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
        progress(f"[{i}/{len(todo)}] {row.date} {row.accession or ''}: "
                 + (row.error or f"report {row.report_dlp or 0:.0f}, headers {row.new_dlp:.0f}"
                    f" ({row.change:+.0%}), {row.new_events} vs {row.stored_events} events"
                    f"  {row.grouped}" if row.change is not None else row.error or "?"))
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
