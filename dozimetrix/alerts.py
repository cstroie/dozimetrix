"""Alert evaluation: rules (alert_rule) applied to studies, one alert per rule and study.

Runs for each ingested study (best effort, never blocks an import) and in batch
(``dozimetrix alerts evaluate``) for history. Re-evaluating is idempotent: an existing
alert for the same rule and study is kept as it is, with its acknowledgement.

Notifications are separate (``notify.dispatch``), so a slow mail server never delays
ingestion.

Device rules (``device_silent``, ``device_drift``) look at a device over time, not at one
study: ``evaluate_devices`` runs them as of a moment (hourly from the receiver, and over
history from ``dozimetrix alerts evaluate``). Their alert hangs on the device's latest
study, and its ``study_datetime`` is the moment the condition was seen.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections import Counter, defaultdict
from collections.abc import Iterable

from sqlalchemy import func, not_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import hybrid
from .db.models import (
    Alert,
    AlertRule,
    Classification,
    Code,
    CodeSystem,
    Device,
    Event,
    SizeSource,
    Study,
)
from .devices import device_names
from .devices import label as device_label
from .qa import Factors
from .query import test_study
from .ssde import aggregate as ssde_aggregate
from .stats import DAP_METRICS, METRICS, median

PREFETCH_MIN = 5  # studies in a chunk from which the window rules prefetch
WINDOW_KINDS = ("cumulative", "count", "repeat_exam")  # per patient, over window_days
COPY_GAP = dt.timedelta(minutes=2)  # as quality.possible_duplicate: a copy, not a repeat
STUDY_METRICS = {k: m.column for k, m in METRICS.items() if m.level == "study"}
# per-series / per-exposure metrics: a threshold rule takes the study's highest value
EVENT_VALUE = {"ssde": ssde_aggregate}  # a topogram estimate is not alerted on
UNITS = {"Gy": "Gy", "Gy.cm2": "Gy·cm²", "mGy": "mGy", "mGy.cm": "mGy·cm", "mGy.cm2": "mGy·cm²",
         "s": "s", "MBq": "MBq", "mSv": "mSv"}
# stored in Gy / Gy·cm² (DICOM); written in mGy / mGy·cm², as the web pages show them
SHOWN = {"Gy": (1000.0, "mGy"), "Gy.cm2": (1000.0, "mGy.cm2")}
BATCH = 1000
DEVICE_KINDS = ("device_silent", "device_drift", "drl_sustained", "device_di",
                "protocol_drift", "qa_due")
RETIRED_DAYS = 90  # a device silent for longer is retired, not broken (it alerted at day 4)
SUSTAINED_MIN_N = 20  # as the DRL page: fewer values per room and quarter are not compared
# device drift: the last two weeks, each against the 12 weeks before them
DRIFT_WEEK, DRIFT_BASE = dt.timedelta(days=7), dt.timedelta(days=84)
DRIFT_MIN_WEEK, DRIFT_MIN_BASE = 10, 30
PD_MIN_BASE, PD_MIN_WEEK = 10, 3  # protocol drift: series in the base period / in each week
PD_BASE = dt.timedelta(days=56)
PD_KV_STEP = 10.0  # a median kV that moves by a step (the usual 80 / 100 / 120 / 140)
DI_MIN_N, DI_MIN_OUT = 20, 8  # exposures with a DI in the window; of them outside the limits


def _num(v: float) -> str:
    """3 significant digits without exponents: 1130, 8.22, 0.92."""
    return f"{v:.0f}" if abs(v) >= 100 else f"{v:.3g}"


def _shown(v: float, unit: str | None) -> tuple[float, str | None]:
    """A value in its stored unit → the value and unit code it is written in."""
    f, u = SHOWN.get(unit or "", (1.0, unit))
    return v * f, u


def _fmt(v: float, unit: str | None) -> str:
    if unit == "s" and v >= 60:
        return f"{v / 60:.1f} min"
    v, unit = _shown(v, unit)
    return f"{_num(v)} {UNITS.get(unit or '', unit or '')}".strip()


def _applies(rule: AlertRule, s: Study) -> bool:
    if rule.modality and not hybrid.matches(s.modality, s.total_dlp, _modalities(rule)):
        return False
    return not (rule.max_age_days is not None
                and (s.age_days is None or s.age_days >= rule.max_age_days))


def _metric_value(metric: str | None, s: Study, events: list[Event], dap_factor: float = 1.0
                  ) -> tuple:
    """(value, where): a study metric, or the highest value of a per-event metric over the
    study's events (localizers left out), with the series it came from. A DAP is times the
    DAP meter's calibration of the device (QA register)."""
    m = METRICS.get(metric or "")
    if m is None:
        return None, ""
    k = dap_factor if metric in DAP_METRICS else 1.0
    if m.level == "study":
        v = getattr(s, m.column.key)
        return (None if v is None else v * k), ""
    raw = EVENT_VALUE.get(metric) or (lambda e: getattr(e, m.column.key))

    def get(e):
        v = raw(e)
        return None if v is None else v * k
    best = max(((v, e) for e in events if not e.is_localizer
                for v in (get(e),) if v is not None), default=None, key=lambda x: x[0])
    if best is None:
        return None, ""
    return best[0], f" ({best[1].protocol})" if best[1].protocol else ""


# Rules of one ladder measure the same thing (same kind, metric, modalities, unit, window) at
# different levels: the 2x and the 5x DRL; the CTDIvol limits of 50 (under 6 y), 60 (under 18 y)
# and 80 mGy. A study raises only the highest rung it reached: the lower ones are not raised,
# and open lower ones already there are "superseded". The age range is not part of the key:
# every rule that fired applies to this study, so a child under 6 above 60 mGy keeps the 60.
LADDER_KINDS = ("threshold", "drl_ratio", "cumulative", "count", "repeat_exam")


def _ladder(rule: AlertRule) -> tuple | None:
    if rule.kind not in LADDER_KINDS:
        return None
    return (rule.kind, rule.metric, rule.modality, rule.unit, rule.window_days, rule.region)


def supersede(session: Session, study_ids: Iterable[int]) -> int:
    """Per study and ladder, mark the open alerts below the highest rung as superseded.
    Acknowledged ones keep their acknowledgement; superseded ones are not counted as open
    and not notified. Returns how many were superseded."""
    ids = sorted(set(study_ids))
    n = 0
    for i in range(0, len(ids), BATCH):
        top: dict[tuple, float] = {}
        rows = session.execute(
            select(Alert, AlertRule).join(AlertRule, AlertRule.id == Alert.rule_id)
            .where(Alert.study_id.in_(ids[i:i + BATCH]), Alert.status != "superseded")).all()
        for a, r in rows:
            key = _ladder(r)
            if key is not None:
                k = (a.study_id, key)
                top[k] = max(top.get(k, r.threshold), r.threshold)
        for a, r in rows:
            key = _ladder(r)
            if key is not None and a.status == "open" and r.threshold < top[(a.study_id, key)]:
                a.status = "superseded"
                n += 1
    session.flush()
    return n


class Evaluator:
    def __init__(self, session: Session):
        from .quality import Checker

        self.session = session
        self.rules = list(session.scalars(select(AlertRule).where(AlertRule.enabled.is_(True))))
        self.checker = Checker(session) if any(r.kind == "drl_ratio" for r in self.rules) \
            else None
        self.factors = Factors(session)  # DAP meter calibrations of the QA register
        self._regions: dict[str, str] = {}  # exam code -> body region, for rules limited to one
        if any(r.region for r in self.rules):
            from .ctdose import region_codes

            self._regions = region_codes(session)[1]
        # per-chunk prefetch for the per-patient window rules (see prefetch)
        self._studies: dict[int, dict[int, list]] = {}  # rule id -> patient -> study rows
        self._alerts: dict[int, dict[int, list]] = {}  # rule id -> patient -> (study id, when)
        self._exams: dict[int, dict[int, list]] = {}  # repeat_exam: rule -> patient -> rows

    def _drl_ratio(self, s: Study, events: list[Event], national: dict) -> tuple | None:
        """The highest (value, reference, unit, code) ratio of the study's exams."""
        if self.checker is None:
            return None
        band = self.checker.band(s.age_days)
        best = None
        drl = self.checker.drl

        def consider(value, code, quantity, unit, eid=None):
            nonlocal best
            ref = drl.get((code, band, quantity))
            if ref is None and quantity == "mgd":  # mammography DRLs have no age band
                ref = drl.get((code, None, quantity))
            if ref is None and quantity in ("dlp", "dap"):  # adults: the European DRL (RP 180)
                adult = self.checker.adult_ref(s, national, eid, quantity)
                if adult:
                    code, ref = adult
            if ref and value:
                cand = (value / ref, value, ref, unit, code)
                best = max(best, cand) if best else cand

        sums: dict[tuple[str, int | None], float] = defaultdict(float)
        mgd: dict[tuple, float] = defaultdict(float)  # (code, breast or None) -> MGD
        for e in events:
            if e.is_localizer:
                continue
            if s.modality == "CT" or (e.dlp and s.modality in hybrid.NM_MODALITIES):
                consider(e.dlp, national.get(e.id) or national.get(None), "dlp", "mGy.cm", e.id)
            elif s.modality == "MG":
                code = national.get(e.id)
                if code and e.agd:
                    from .drl import PER_BREAST

                    mgd[(code, e.laterality if code in PER_BREAST else None)] += e.agd
            elif e.dap:
                rx = s.modality in ("DX", "CR", "MG")
                code = national.get(e.id) if rx else national.get(None)
                eid = e.id if rx else None
                code = code or (getattr(national, "adult", {}).get(eid)
                                or getattr(national, "adult", {}).get(None))
                if code:
                    sums[code, eid] += e.dap * self.factors.at(s.device_id, s.study_datetime)
        for (code, eid), dap in sums.items():
            consider(dap, code, "dap", "Gy.cm2", eid)
        for (code, _side), v in mgd.items():
            consider(v, code, "mgd", "mGy")
        if s.modality in hybrid.NM_MODALITIES:
            consider(s.admin_activity_mbq, national.get(None), "activity", "MBq")
        return best

    def _band_hit(self, s: Study, events: list[Event]) -> tuple | None:
        """A series whose protocol name states an age or weight band the patient is not in
        (an adult protocol on a child, a 1–6 y protocol on a 12 y old)."""
        from .protocols import band_mismatch

        weight_known = s.weight_source != SizeSource.estimated_reference
        bad: dict[str, str] = {}
        for e in events:
            if e.is_localizer or not e.protocol or e.protocol in bad:
                continue
            why = band_mismatch(e.protocol, s.age_days, s.weight_kg, weight_known)
            if why:
                bad[e.protocol] = why
        if not bad:
            return None
        name, why = next(iter(bad.items()))
        more = f" (+{len(bad) - 1} more)" if len(bad) > 1 else ""
        return (float(len(bad)), None, None, f"Protocol {name}: patient {why}{more}")

    def _metric_col(self, rule: AlertRule):
        """The study column a window rule sums: a DAP is the corrected one."""
        col = STUDY_METRICS.get(rule.metric, Study.n_events)
        return self.factors.apply(col) if rule.metric in DAP_METRICS else col

    def prefetch(self, studies: list[Study]) -> None:
        """Load, per window rule, the studies and alerts of the chunk's patients in one
        query each, instead of two queries per study and rule. Not worth it for a couple
        of studies (the per-study queries are used then)."""
        self._studies.clear()
        self._alerts.clear()
        self._exams.clear()
        if len(studies) < PREFETCH_MIN:
            return
        for rule in self.rules:
            if rule.kind not in WINDOW_KINDS:
                continue
            todo = [s for s in studies if s.patient_id and s.study_datetime
                    and _applies(rule, s)]
            if not todo:
                continue
            w = dt.timedelta(days=rule.window_days or 0)
            pats = {s.patient_id for s in todo}
            lo = min(s.study_datetime for s in todo) - w
            hi = max(s.study_datetime for s in todo) + w
            col = self._metric_col(rule)
            rows: dict[int, list] = {p: [] for p in pats}
            for pid, sid, when, mod, dlp, v in self.session.execute(
                    select(Study.patient_id, Study.id, Study.study_datetime, Study.modality,
                           Study.total_dlp, col)
                    .where(Study.patient_id.in_(pats), Study.study_datetime > lo,
                           Study.study_datetime <= hi)):
                rows[pid].append((when, sid, mod, dlp, v))
            raised: dict[int, list] = {p: [] for p in pats}
            for pid, sid, when in self.session.execute(
                    select(Study.patient_id, Alert.study_id, Alert.study_datetime)
                    .join(Study, Study.id == Alert.study_id)
                    .where(Alert.rule_id == rule.id, Study.patient_id.in_(pats),
                           Alert.study_datetime > lo, Alert.study_datetime < hi)):
                raised[pid].append((sid, when))
            self._studies[rule.id], self._alerts[rule.id] = rows, raised
            if rule.kind == "repeat_exam":
                self._exams[rule.id] = self._exam_rows(pats, lo, hi, rule)

    def note_alert(self, rule_id: int, s: Study, when: dt.datetime | None) -> None:
        """An alert raised during the chunk counts for the studies evaluated after it."""
        cached = self._alerts.get(rule_id)
        if cached is not None and s.patient_id in cached:
            cached[s.patient_id].append((s.id, when))

    def _window(self, rule: AlertRule, s: Study) -> tuple[float, int]:
        """Sum of the metric and number of studies for the patient over the window."""
        rows = self._studies.get(rule.id, {}).get(s.patient_id)
        if rows is not None:
            mods = _modalities(rule) if rule.modality else None
            lo = s.study_datetime - dt.timedelta(days=rule.window_days or 0)
            sel = [v for when, _sid, mod, dlp, v in rows
                   if lo < when <= s.study_datetime
                   and (mods is None or hybrid.matches(mod, dlp, mods))]
            return float(sum(v for v in sel if v is not None)), len(sel)
        lo = s.study_datetime - dt.timedelta(days=rule.window_days or 0)
        q = select(func.count(), func.sum(self._metric_col(rule))) \
            .where(Study.patient_id == s.patient_id, Study.study_datetime > lo,
                   Study.study_datetime <= s.study_datetime)
        if rule.modality:
            q = q.where(hybrid.modality_in(_modalities(rule)))
        n, total = self.session.execute(q).one()
        return float(total or 0), int(n or 0)

    def _exam_rows(self, pats: set[int], lo: dt.datetime, hi: dt.datetime,
                   rule: AlertRule) -> dict[int, list]:
        """Patient -> (when, study id, device, exam codes) of the rule's modalities."""
        from .quality import _national_codes

        q = select(Study.patient_id, Study.id, Study.study_datetime, Study.device_id,
                   Study.modality, Study.total_dlp) \
            .where(Study.patient_id.in_(pats), Study.study_datetime > lo,
                   Study.study_datetime <= hi)
        mods = _modalities(rule)
        found = [r for r in self.session.execute(q)
                 if mods is None or hybrid.matches(r[4], r[5], mods)]
        codes: dict[int, dict] = {}
        ids = [r[1] for r in found]
        for i in range(0, len(ids), BATCH):
            codes.update(_national_codes(self.session, ids[i:i + BATCH]))
        out: dict[int, list] = {p: [] for p in pats}
        for pid, sid, when, dev, _mod, _dlp in found:
            out[pid].append((when, sid, dev, set(codes.get(sid, {}).values())))
        return out

    def _repeat(self, rule: AlertRule, s: Study, codes: set[str]) -> tuple[int, str] | None:
        """(studies, code): the most often repeated of the study's exam codes over the window,
        this study included. Copies of a study (same device within 2 minutes of each other)
        count once."""
        if not codes:
            return None
        lo = s.study_datetime - dt.timedelta(days=rule.window_days or 0)
        rows = self._exams.get(rule.id, {}).get(s.patient_id)
        if rows is None:
            rows = self._exam_rows({s.patient_id}, lo, s.study_datetime, rule)[s.patient_id]
        seen = [(s.study_datetime, s.id, s.device_id, codes)]
        seen += [r for r in rows if r[1] != s.id and lo < r[0] <= s.study_datetime]
        seen.sort(key=lambda r: (r[0], r[1]))
        best: tuple[int, str] | None = None
        for code in sorted(codes):
            kept: list[tuple] = []  # one (when, device) per group of copies
            for when, _sid, dev, other in seen:
                if code in other and not any(d == dev and abs(when - w) < COPY_GAP
                                             for w, d in kept):
                    kept.append((when, dev))
            if len(kept) > 1 and (best is None or len(kept) > best[0]):
                best = (len(kept), code)
        return best

    def _raised_in_window(self, rule: AlertRule, s: Study) -> bool:
        """Per-patient rules alert once per window: not again for every further study of
        the same patient (the next alert comes after a new window has passed)."""
        # either side of the study: studies may be evaluated out of date order (a backfill
        # runs newest first)
        w = dt.timedelta(days=rule.window_days or 0)
        cached = self._alerts.get(rule.id, {}).get(s.patient_id)
        if cached is not None:
            return any(sid != s.id and s.study_datetime - w < when < s.study_datetime + w
                       for sid, when in cached if when is not None)
        return self.session.scalar(
            select(func.count()).select_from(Alert).join(Study, Study.id == Alert.study_id)
            .where(Alert.rule_id == rule.id, Study.patient_id == s.patient_id,
                   Alert.study_id != s.id,
                   Alert.study_datetime > s.study_datetime - w,
                   Alert.study_datetime < s.study_datetime + w)) > 0

    def check(self, s: Study, events: list[Event], national: dict) -> list[dict]:
        out = []
        top: dict[tuple, float] = {}  # ladder -> its highest rung that fired
        region = self._regions.get(national.get(None) or "")
        for rule in self.rules:
            if not _applies(rule, s):
                continue
            if rule.region and region is not None and region != rule.region:
                continue  # a head rule on a lumbar study; no known region: still checked
            hit = None
            if rule.kind == "threshold":
                v, where = _metric_value(rule.metric, s, events,
                                         self.factors.at(s.device_id, s.study_datetime))
                if v is not None and v >= rule.threshold:
                    hit = (v, rule.threshold, rule.unit,
                           f"{METRICS[rule.metric].label} {_fmt(v, rule.unit)} ≥ "
                           f"{_fmt(rule.threshold, rule.unit)}{where}")
            elif rule.kind == "drl_ratio":
                r = self._drl_ratio(s, events, national)
                if r and r[0] >= rule.threshold:
                    ratio, v, ref, unit, code = r
                    hit = (v, ref * rule.threshold, unit,
                           f"{code}: {_fmt(v, unit)} = {ratio:.1f} × DRL {_fmt(ref, unit)}")
            elif rule.kind == "protocol_band":
                hit = self._band_hit(s, events)
            elif rule.kind == "pregnant":
                if s.pregnant:
                    from .conceptus import estimate
                    from .ctdose import REGION

                    weeks = f", {s.gestation_weeks} weeks" if s.gestation_weeks else ""
                    est = estimate(s, events, REGION.get(national.get(None) or ""))
                    hit = (float(s.gestation_weeks or 0), None, None,
                           f"Pregnant patient{weeks}: {s.modality}"
                           + (f" — {est['text']}" if est["text"] else ""))
            elif (rule.kind == "repeat_exam" and s.patient_id and s.study_datetime
                  and not self._raised_in_window(rule, s)):
                r = self._repeat(rule, s, set(national.values()))
                if r and r[0] >= rule.threshold:
                    hit = (float(r[0]), rule.threshold, None,
                           f"{r[1]}: {r[0]} studies in {rule.window_days} days")
            elif (rule.kind in ("cumulative", "count") and s.patient_id and s.study_datetime
                  and not self._raised_in_window(rule, s)):
                total, n = self._window(rule, s)
                if rule.kind == "cumulative" and total >= rule.threshold and n > 1:
                    hit = (total, rule.threshold, rule.unit,
                           f"Σ {_fmt(total, rule.unit)} in {n} studies / "
                           f"{rule.window_days} d ≥ {_fmt(rule.threshold, rule.unit)}")
                elif rule.kind == "count" and n >= rule.threshold:
                    hit = (float(n), rule.threshold, None,
                           f"{n} studies in {rule.window_days} days")
            if hit:
                v, limit, unit, msg = hit
                out.append((rule, {"rule_id": rule.id, "study_id": s.id,
                                   "study_datetime": s.study_datetime,
                                   "severity": rule.severity, "value": v,
                                   "limit_value": limit, "unit": unit,
                                   "message": msg[:512], "status": "open"}))
                key = _ladder(rule)
                if key is not None:
                    top[key] = max(top.get(key, rule.threshold), rule.threshold)
        return [a for rule, a in out
                if (key := _ladder(rule)) is None or rule.threshold >= top[key]]


def evaluate(session: Session, study_ids: Iterable[int],
             evaluator: Evaluator | None = None) -> Counter:
    """Evaluate the enabled rules for the studies; insert new alerts. Returns counters."""
    from .quality import _national_codes

    ev = evaluator or Evaluator(session)
    stats: Counter = Counter()
    if not ev.rules:
        return stats
    ids = sorted(set(study_ids))
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        # test and phantom records raise no alerts
        studies = list(session.scalars(
            select(Study).where(Study.id.in_(chunk), not_(test_study()))
            .order_by(Study.study_datetime, Study.id)))
        events: dict[int, list[Event]] = defaultdict(list)
        for e in session.scalars(select(Event).where(Event.study_id.in_(chunk))):
            events[e.study_id].append(e)
        national = _national_codes(session, chunk)
        existing = {(a.rule_id, a.study_id): a for a in session.scalars(
            select(Alert).where(Alert.study_id.in_(chunk)))}
        ev.prefetch(studies)
        for s in studies:
            stats["studies"] += 1
            for a in ev.check(s, events.get(s.id, []), national.get(s.id, {})):
                old = existing.get((a["rule_id"], a["study_id"]))
                if old is not None:
                    # a cumulative dose report may raise the value: keep the alert (and
                    # its acknowledgement) but show the current value while it is open
                    if old.status == "open" and old.value != a["value"]:
                        old.value, old.message = a["value"], a["message"]
                        stats["updated"] += 1
                    else:
                        stats["kept"] += 1
                    continue
                try:
                    with session.begin_nested():
                        session.add(Alert(**a))
                except IntegrityError:  # a concurrent worker raised it first
                    stats["kept"] += 1
                    continue
                stats["new"] += 1
                stats[f"new_{a['severity']}"] += 1
                ev.note_alert(a["rule_id"], s, a["study_datetime"])
        session.flush()
        stats["superseded"] += supersede(session, [s.id for s in studies])
        ev.prefetch([])  # drop the chunk's cache
    return stats


def evaluate_range(session: Session, start: dt.datetime | None = None,
                   end: dt.datetime | None = None, progress=None) -> Counter:
    q = select(Study.id)
    if start:
        q = q.where(Study.study_datetime >= start)
    if end:
        q = q.where(Study.study_datetime < end)
    ids = list(session.scalars(q.order_by(Study.study_datetime)))
    ev = Evaluator(session)
    total: Counter = Counter()
    for i in range(0, len(ids), 20 * BATCH):
        total += evaluate(session, ids[i:i + 20 * BATCH], ev)
        session.commit()
        if progress:
            progress(f"{min(i + 20 * BATCH, len(ids))}/{len(ids)} studies, "
                     f"{total['new']} new alerts")
    return total


def counts(session: Session, status: str | None = None, **filters) -> dict:
    """Total and per rule / level / modality for the filtered alerts."""
    base = (select(AlertRule.key, AlertRule.name, Alert.severity, Study.modality, func.count())
            .select_from(Alert).join(AlertRule, AlertRule.id == Alert.rule_id)
            .join(Study, Study.id == Alert.study_id))
    rows = session.execute(_filtered(base, status, **filters)
                           .group_by(AlertRule.key, AlertRule.name, Alert.severity,
                                     Study.modality)).all()
    by_rule: dict[str, dict] = {}
    by_level: Counter = Counter()
    by_mod: Counter = Counter()
    for _key, _name, sev, mod, n in rows:
        by_level[sev] += n
        by_mod[mod] += n
    # the per-rule counts ignore the rule filter, so the rule dropdown keeps listing every rule
    for key, name, n in session.execute(
            _filtered(select(AlertRule.key, AlertRule.name, func.count())
                      .select_from(Alert).join(AlertRule, AlertRule.id == Alert.rule_id)
                      .join(Study, Study.id == Alert.study_id),
                      status, **{**filters, "rule": None})
            .group_by(AlertRule.key, AlertRule.name)):
        by_rule[key] = {"rule": key, "name": name, "n": n}
    return {"total": sum(by_level.values()), "by_rule": sorted(by_rule.values(),
                                                                key=lambda x: -x["n"]),
            "by_level": dict(by_level), "by_modality": dict(by_mod)}


def acknowledge(session: Session, ids: list[int], username: str, note: str | None,
                when: dt.datetime) -> int:
    n = 0
    for a in session.scalars(select(Alert).where(Alert.id.in_(ids), Alert.status == "open")):
        a.status, a.ack_by, a.ack_at = "acknowledged", username, when
        a.ack_note = (note or "")[:1024] or None
        n += 1
    session.flush()
    return n


TEST_STUDY_ACK = "test / phantom study"  # the note of an acknowledgement made by the marking


def reopen_test_acks(session: Session, study_id: int) -> int:
    """Open again the study's alerts acknowledged when it was marked a test or phantom study
    (``TEST_STUDY_ACK``); those a person acknowledged keep their acknowledgement."""
    n = 0
    for a in session.scalars(select(Alert).where(Alert.study_id == study_id,
                                                 Alert.status == "acknowledged",
                                                 Alert.ack_note == TEST_STUDY_ACK)):
        a.status, a.ack_by, a.ack_at, a.ack_note = "open", None, None, None
        n += 1
    session.flush()
    return n


def open_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Alert)
                          .where(Alert.status == "open")) or 0


def _value_limit(a: Alert, r: AlertRule) -> tuple[str, str]:
    """Short value and limit texts for the alert queue."""
    v = a.value or 0.0
    if r.kind == "drl_ratio" and a.limit_value:
        ref = a.limit_value / r.threshold
        return _fmt(v, a.unit), f"DRL {_fmt(ref, a.unit)} ({v / ref:.1f}×)"
    if r.kind == "cumulative":
        return f"Σ {_fmt(v, a.unit)}", f"≥ {_fmt(r.threshold, a.unit)} / {r.window_days} d"
    if r.kind in ("count", "repeat_exam"):
        return f"{v:.0f} studies", f"≥ {r.threshold:.0f} / {r.window_days} d"
    if r.kind == "device_silent":
        return f"{v:.1f} days", f"≥ {r.threshold:g} d"
    if r.kind == "drl_sustained":
        return f"{v:.2f}× DRL", f"≥ {r.threshold:g}× (2 quarters)"
    if r.kind == "qa_due":
        return (f"{-v:.0f} d overdue" if v < 0 else f"in {v:.0f} d"), f"≤ {r.threshold:.0f} d ahead"
    if r.kind == "protocol_drift":
        return f"{v:.0f} parameter{'s' if v > 1 else ''}", f"≥ {r.threshold:.0%} / 10 kV"
    if r.kind == "device_di":
        return f"{v:.0f} % outside", f"≥ {r.threshold:g} % (DI −2…+3)"
    if r.kind == "device_drift":
        return f"{v:.2f}×", f"≥ {r.threshold:g}× (2 weeks)"
    if r.kind == "protocol_band":
        return f"{v:.0f} protocol{'s' if v > 1 else ''}", "band ≠ patient"
    if r.kind == "pregnant":
        return (f"{v:.0f} weeks" if v else "pregnant"), "—"
    return _fmt(v, a.unit), f"≥ {_fmt(a.limit_value or r.threshold, a.unit)}"


def _filtered(q, status=None, rule=None, level=None, since=None, until=None, modality=None):
    if status and status != "all":
        q = q.where(Alert.status == status)
    elif not status or status == "all":  # superseded ones only when asked for
        q = q.where(Alert.status != "superseded")
    if rule:
        q = q.where(AlertRule.key == rule)
    if level:
        q = q.where(Alert.severity == level)
    if since:
        q = q.where(Alert.study_datetime >= since)
    if until:
        q = q.where(Alert.study_datetime < until)
    if modality:
        q = q.where(_modality_cond(modality))
    return q


def _modality_cond(value: str):
    """A modality filter as the study list applies it: a group code (DX = DX and CR) or a
    comma list of modalities, with a device's modality correction replacing the stored one."""
    from .modality_profiles import PROFILES

    mods: list[str] = []
    for v in value.upper().split(","):
        v = v.strip()
        p = next((x for x in PROFILES if x["code"] == v), None)
        mods += p["modalities"] if p else [v] if v else []
    corrected = select(Device.id).where(Device.modality_override.is_not(None))
    return ((Study.modality.in_(mods)
             & (Study.device_id.is_(None) | Study.device_id.not_in(corrected)))
            | Study.device_id.in_(select(Device.id).where(Device.modality_override.in_(mods))))


def listing(session: Session, status: str | None = "open", limit: int = 50,
            names: dict[int, str] | None = None, offset: int = 0, **filters) -> list[dict]:
    """Alerts for the UI, newest study first (shape of the overview alert queue).
    Filters: rule (key), level, since/until (datetime), modality."""
    q = (select(Alert, AlertRule, Study).join(AlertRule, AlertRule.id == Alert.rule_id)
         .join(Study, Study.id == Alert.study_id))
    q = _filtered(q, status, **filters)
    q = q.order_by(Alert.study_datetime.desc(), Alert.id.desc()).offset(offset).limit(limit)
    names = names or device_names(session)
    kinds = {"threshold": None, "drl_ratio": "> DRL", "cumulative": "CUMUL.", "count": "REPEAT",
             "repeat_exam": "SAME EXAM",
             "pregnant": "PREGNANT", "device_silent": "SILENT", "device_drift": "DRIFT",
             "drl_sustained": "> DRL ×2Q", "protocol_band": "BAND", "device_di": "DI",
             "protocol_drift": "PROTOCOL", "qa_due": "QA"}
    out = []
    rows = session.execute(q).all()
    swallowed: dict[int, list[str]] = {}  # study -> the lower alerts its alert superseded
    for sid, name in session.execute(
            select(Alert.study_id, AlertRule.name).join(AlertRule, AlertRule.id == Alert.rule_id)
            .where(Alert.study_id.in_({s.id for _a, _r, s in rows}),
                   Alert.status == "superseded").order_by(Alert.id)):
        swallowed.setdefault(sid, []).append(name)
    for a, r, s in rows:
        kind = kinds.get(r.kind) or {"kar_total": "KA,R", "dap_total": "DAP",
                                     "fluoro_time": "FLUORO", "ctdivol_max": "CTDI",
                                     "dlp_total": "DLP", "psd": "PSD", "ssde": "SSDE",
                                     "effective_dose": "E"}.get(
            r.metric or "", "DOSE")
        acc = None if s.accession_is_hashed else s.accession
        value, limit = _value_limit(a, r)
        out.append({
            "id": a.id, "study_id": s.id, "level": a.severity, "kind": kind,
            "rule": r.key, "rule_name": r.name,
            "title": " · ".join(x for x in (
                a.message.split(":")[0] if r.kind == "drl_ratio" else None,
                None if r.kind in DEVICE_KINDS else s.study_description or s.modality,
                names.get(s.device_id)) if x),
            "accession": acc or f"#{s.id}",
            "time": a.study_datetime.isoformat(timespec="minutes") if a.study_datetime else None,
            "value": value, "limit": limit,
            "message": a.message, "status": a.status, "ack_by": a.ack_by,
            "ack_at": a.ack_at.isoformat(timespec="minutes") if a.ack_at else None,
            "ack_note": a.ack_note, "modality": s.modality, "severity": a.severity,
            "also": swallowed.get(s.id, []) if r.kind in LADDER_KINDS else [],
        })
    return out


def window_studies(session: Session, alert_id: int,
                   names: dict[int, str] | None = None) -> list[dict] | None:
    """The patient's studies behind a per-patient (cumulative / count) alert: every study in
    the rule's window ending at the alert's study, the study itself included (``current``).
    None if the alert does not exist; an empty list for rules that are not per-patient."""
    a = session.get(Alert, alert_id)
    if a is None:
        return None
    r, s = session.get(AlertRule, a.rule_id), session.get(Study, a.study_id)
    if r.kind not in WINDOW_KINDS or not s.patient_id or not s.study_datetime:
        return []
    names = names or device_names(session)
    lo = s.study_datetime - dt.timedelta(days=r.window_days or 0)
    q = select(Study).where(Study.patient_id == s.patient_id, Study.study_datetime > lo,
                            Study.study_datetime <= s.study_datetime)
    if r.modality:
        q = q.where(hybrid.modality_in(_modalities(r)))
    found = list(session.scalars(q.order_by(Study.study_datetime, Study.id)))
    from .quality import _national_codes

    codes = _national_codes(session, [x.id for x in found])
    if r.kind == "repeat_exam":  # only the studies that share an exam code with this one
        mine = set(codes.get(s.id, {}).values())
        found = [x for x in found if mine & set(codes.get(x.id, {}).values())]
    return [{"id": x.id, "current": x.id == s.id,
             "accession": None if x.accession_is_hashed else x.accession,
             "time": x.study_datetime.isoformat(timespec="minutes"), "modality": x.modality,
             "description": x.study_description, "device": names.get(x.device_id),
             "dap": x.total_dap, "dlp": x.total_dlp, "ctdivol_max": x.ctdivol_max,
             "kar": x.total_rp_dose, "effective_dose": x.effective_dose_msv,
             "exams": sorted(set(codes.get(x.id, {}).values()))}
            for x in found]


# ------------------------------------------------------------------ device rules


def _local_devices(session: Session) -> dict[int, str]:
    return {d.id: device_label(d)
            for d in session.scalars(select(Device).where(Device.is_local.is_(True),
                                                          Device.merged_into_id.is_(None),
                                                          Device.decommissioned.is_not(True)))}


def _modalities(rule: AlertRule) -> list[str] | None:
    return [m.strip().upper() for m in rule.modality.split(",")] if rule.modality else None


def _latest_study(session: Session, device_id: int, lo: dt.datetime, hi: dt.datetime,
                  mods: list[str] | None) -> int | None:
    q = select(Study.id).where(Study.device_id == device_id, Study.study_datetime > lo,
                               Study.study_datetime <= hi)
    if mods:
        q = q.where(Study.modality.in_(mods))
    return session.scalar(q.order_by(Study.study_datetime.desc(), Study.id.desc()).limit(1))


def _silent(session: Session, rule: AlertRule, now: dt.datetime) -> list[dict]:
    """Local devices with no study for ``threshold`` days that, over the ``window_days``
    (default 28) before their last study, averaged at least one study a day: a broken
    dose report export or PACS link rather than a quiet room. Not after 90 days (retired)."""
    window = dt.timedelta(days=rule.window_days or 28)
    mods = _modalities(rule)
    devices = _local_devices(session)
    q = (select(Study.device_id, func.max(Study.study_datetime))
         .where(Study.device_id.in_(devices), Study.study_datetime <= now)
         .group_by(Study.device_id))
    if mods:
        q = q.where(Study.modality.in_(mods))
    out = []
    for did, last in session.execute(q):
        days = (now - last).total_seconds() / 86400
        if not rule.threshold <= days <= RETIRED_DAYS:  # longer: a retired room
            continue
        cq = select(func.count()).where(Study.device_id == did,
                                        Study.study_datetime > last - window,
                                        Study.study_datetime <= last)
        if mods:
            cq = cq.where(Study.modality.in_(mods))
        n = session.scalar(cq)
        if n < window.days:
            continue
        out.append({"study_id": _latest_study(session, did, last - dt.timedelta(seconds=1),
                                              last, mods),
                    "value": days, "limit_value": rule.threshold, "unit": "d",
                    "message": f"{devices[did]}: no studies for {days:.1f} days (last "
                               f"{last:%Y-%m-%d %H:%M}; {n} in the {window.days} days "
                               "before)"})
    return out


def _drift_samples(session: Session, lo: dt.datetime, hi: dt.datetime,
                   devices: list[int], mods: list[str] | None) -> list[tuple]:
    """(device, national exam code, age days, time, dose, study id): CT DLP and
    fluoroscopy DAP per study, radiography DAP per projection."""
    from . import pack

    sys_ids = list(session.scalars(select(CodeSystem.id)
                                   .where(CodeSystem.key.in_(pack.exam_systems(session)))))
    if not sys_ids:
        return []
    base = [Study.device_id.in_(devices), Study.study_datetime > lo, Study.study_datetime <= hi]
    out = []
    study_mods = [m for m in ("CT", "RF", "XA") if not mods or m in mods]
    if study_mods:
        dose = func.coalesce(Study.total_dlp, Factors(session).apply(Study.total_dap))
        out += session.execute(
            select(Study.device_id, Code.code, Study.age_days, Study.study_datetime, dose,
                   Study.id)
            .join(Classification, (Classification.study_id == Study.id)
                  & Classification.event_id.is_(None))
            .join(Code, (Code.id == Classification.code_id) & (Code.system_id.in_(sys_ids)))
            .where(*base, Study.modality.in_(study_mods), dose > 0)).all()
    rx_mods = [m for m in ("DX", "CR") if not mods or m in mods]
    if rx_mods:
        out += session.execute(
            select(Study.device_id, Code.code, Study.age_days, Study.study_datetime,
                   Factors(session).apply(Event.dap),
                   Study.id)
            .join(Event, Event.study_id == Study.id)
            .join(Classification, Classification.event_id == Event.id)
            .join(Code, (Code.id == Classification.code_id) & (Code.system_id.in_(sys_ids)))
            .where(*base, Study.modality.in_(rx_mods), Event.dap > 0)).all()
    return out



def _drift(session: Session, rule: AlertRule, now: dt.datetime) -> list[dict]:
    """A device's median dose for an exam and age group, in each of the last two weeks, at
    least ``threshold`` × its median over the 12 weeks before (≥ 10 values a week, ≥ 30
    before). Age groups and two weeks running keep case mix from raising it. Not raised
    again for the same device, exam and group within ``window_days`` (default 28)."""
    from .stats import BandLookup

    devices = _local_devices(session)
    if not devices:
        return []
    from . import pack

    band = BandLookup(session, pack.strata_scheme(session), "age")
    w1, w2, w0 = now - DRIFT_WEEK, now - 2 * DRIFT_WEEK, now - 2 * DRIFT_WEEK - DRIFT_BASE
    groups: dict[tuple, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for did, code, age, t, v, sid in _drift_samples(session, w0, now, list(devices),
                                                    _modalities(rule)):
        b = band(age)
        if b is None:
            continue
        part = "w1" if t > w1 else "w2" if t > w2 else "base"
        groups[(did, code, b)][part].append((t, v, sid))
    quiet = dt.timedelta(days=rule.window_days or 28)
    out = []
    for (did, code, b), g in sorted(groups.items()):
        if len(g["base"]) < DRIFT_MIN_BASE or min(len(g["w1"]), len(g["w2"])) < DRIFT_MIN_WEEK:
            continue
        ref = median([v for _, v, _ in g["base"]])
        r1, r2 = (median([v for _, v, _ in g[w]]) / ref for w in ("w1", "w2"))
        if min(r1, r2) < rule.threshold:
            continue
        key = f"{code} {band.label.get(b, b)} · {devices[did]}"
        if session.scalar(
                select(func.count()).select_from(Alert).join(Study, Study.id == Alert.study_id)
                .where(Alert.rule_id == rule.id, Study.device_id == did,
                       Alert.study_datetime > now - quiet, Alert.study_datetime <= now,
                       Alert.message.startswith(key + ":"))):
            continue
        f, unit = (1.0, "mGy·cm") if code.startswith("CT") else (1000.0, "mGy·cm²")
        out.append({"study_id": max(g["w1"])[2], "value": r1, "limit_value": rule.threshold,
                    "unit": None,
                    "message": f"{key}: median {_num(f * median([v for _, v, _ in g['w1']]))} "
                               f"{unit} this week ({len(g['w1'])}), {r2:.2f}× the week "
                               f"before; 12 weeks before {_num(f * ref)} {unit} "
                               f"({len(g['base'])})"})
    return out


def _di(session: Session, rule: AlertRule, now: dt.datetime) -> list[dict]:
    """A room whose digital radiography exposures sit outside the deviation index limits
    (IEC 62494-1: above +3 or below −2) in at least ``threshold`` % of the exposures that have
    a DI over the last ``window_days`` (default 14): dose creep, a detector or AEC problem, or
    a wrong target. Needs ≥ 20 exposures with a DI and ≥ 8 outside. Once per room and window."""
    from .reports.exposure import deviation_index, outside

    devices = _local_devices(session)
    if not devices:
        return []
    window = dt.timedelta(days=rule.window_days or 14)
    q = (select(Study.device_id, Study.id, Study.study_datetime, Event.deviation_index,
                Event.exposure_index, Event.target_exposure_index)
         .join(Event, Event.study_id == Study.id)
         .where(Study.device_id.in_(list(devices)), Study.study_datetime > now - window,
                Study.study_datetime <= now, Event.is_localizer.is_not(True),
                (Event.deviation_index.is_not(None)) | (Event.exposure_index.is_not(None))))
    mods = _modalities(rule)
    if mods:
        q = q.where(Study.modality.in_(mods))
    rooms: dict[int, list] = defaultdict(list)
    for did, sid, t, di, ei, target in session.execute(q):
        v = deviation_index(di, ei, target)
        if v is not None:
            rooms[did].append((t, sid, v))
    out = []
    for did, rows in sorted(rooms.items()):
        bad = [r for r in rows if outside(r[2])]
        if len(rows) < DI_MIN_N or len(bad) < DI_MIN_OUT \
                or 100.0 * len(bad) / len(rows) < rule.threshold:
            continue
        key = devices[did]
        if session.scalar(
                select(func.count()).select_from(Alert).join(Study, Study.id == Alert.study_id)
                .where(Alert.rule_id == rule.id, Study.device_id == did,
                       Alert.study_datetime > now - window, Alert.study_datetime <= now,
                       Alert.message.startswith(key + ":"))):
            continue
        hi = sum(r[2] > 3.0 for r in bad)
        med = median([r[2] for r in rows])
        share = 100.0 * len(bad) / len(rows)
        out.append({"study_id": max(rows)[1], "value": share, "limit_value": rule.threshold,
                    "unit": "%",
                    "message": f"{key}: {len(bad)} of {len(rows)} exposures ({share:.0f} %) with "
                               f"a deviation index outside −2…+3 in {window.days} days "
                               f"({hi} high, {len(bad) - hi} low); median DI {med:+.1f}"})
    return out


def _protocol_drift(session: Session, rule: AlertRule, now: dt.datetime) -> list[dict]:
    """A CT protocol on a scanner whose kV, effective mAs or CTDIvol changed step-wise: the
    median in each of the last two weeks differs from the median of the 8 weeks before by
    ≥ ``threshold`` (a fraction: 0.25 = 25 %) for the effective mAs and CTDIvol, or by a step
    (10 kV) for the kV, in the same direction. Usually an edited protocol or a software update.
    ≥ 10 series before and ≥ 3 in each week. Once per scanner and protocol per ``window_days``
    (default 28)."""
    from .protocols import _NOT_DIAGNOSTIC, MIN_SCAN_MM, family

    devices = _local_devices(session)
    if not devices:
        return []
    w1, w2, w0 = now - DRIFT_WEEK, now - 2 * DRIFT_WEEK, now - 2 * DRIFT_WEEK - PD_BASE
    q = (select(Study.device_id, Study.id, Study.study_datetime, Event.protocol, Event.kvp,
                Event.ma, Event.rotation_time_s, Event.pitch, Event.ctdivol)
         .join(Event, Event.study_id == Study.id)
         .where(Study.device_id.in_(list(devices)), Study.modality.in_(("CT", "PT")),
                Study.study_datetime > w0, Study.study_datetime <= now,
                Event.is_localizer.is_not(True), Event.protocol.is_not(None),
                or_(Event.event_type.is_(None), Event.event_type != "stationary"),
                or_(Event.scan_length_mm.is_(None), Event.scan_length_mm >= MIN_SCAN_MM)))
    mods = _modalities(rule)
    if mods:
        q = q.where(Study.modality.in_(mods))
    groups: dict[tuple, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for did, sid, t, protocol, kv, ma, rot, pitch, ctdi in session.execute(q):
        name = family(protocol)
        if not name or _NOT_DIAGNOSTIC.search(protocol.lower()):
            continue
        emas = ma * rot / pitch if ma and rot and pitch else None
        part = "w1" if t > w1 else "w2" if t > w2 else "base"
        groups[(did, name)][part].append((t, sid, kv, emas, ctdi))
    quiet = dt.timedelta(days=rule.window_days or 28)
    out = []
    for (did, name), g in sorted(groups.items()):
        if len(g["base"]) < PD_MIN_BASE or min(len(g["w1"]), len(g["w2"])) < PD_MIN_WEEK:
            continue
        changes = []
        for idx, label, step in ((2, "kV", PD_KV_STEP), (3, "eff. mAs", None),
                                 (4, "CTDIvol", None)):
            base = [r[idx] for r in g["base"] if r[idx] is not None]
            a = [r[idx] for r in g["w1"] if r[idx] is not None]
            b = [r[idx] for r in g["w2"] if r[idx] is not None]
            if len(base) < PD_MIN_BASE or len(a) < PD_MIN_WEEK or len(b) < PD_MIN_WEEK:
                continue
            m0, m1, m2 = median(base), median(a), median(b)
            if not m0:
                continue
            if step is not None:
                d1, d2 = m1 - m0, m2 - m0
                hit = abs(d1) >= step and abs(d2) >= step and d1 * d2 > 0
                text = f"{label} {m0:.0f} → {m1:.0f}"
            else:
                d1, d2 = m1 / m0 - 1, m2 / m0 - 1
                hit = abs(d1) >= rule.threshold and abs(d2) >= rule.threshold and d1 * d2 > 0
                text = f"{label} {_num(m0)} → {_num(m1)} ({d1:+.0%})"
            if hit:
                changes.append(text)
        if not changes:
            continue
        key = f"{name} · {devices[did]}"
        if session.scalar(
                select(func.count()).select_from(Alert).join(Study, Study.id == Alert.study_id)
                .where(Alert.rule_id == rule.id, Study.device_id == did,
                       Alert.study_datetime > now - quiet, Alert.study_datetime <= now,
                       Alert.message.startswith(key + ":"))):
            continue
        out.append({"study_id": max(g["w1"])[1], "value": float(len(changes)),
                    "limit_value": rule.threshold, "unit": None,
                    "message": f"{key}: {'; '.join(changes)} over the last 2 weeks "
                               f"({len(g['w1'])} + {len(g['w2'])} series), against the 8 weeks "
                               f"before ({len(g['base'])})"})
    return out


def _qa_due(session: Session, rule: AlertRule, now: dt.datetime) -> list[dict]:
    """A QA test or calibration of a local device (qa.py) overdue, or due within ``threshold``
    days: one alert per device, listing what is due, the worst first (an alert hangs on the
    device's latest study, so a device has one at a time). Again after ``window_days``
    (default 30) until the next one is recorded."""
    from . import qa

    devices = _local_devices(session)
    quiet = dt.timedelta(days=rule.window_days or 30)
    per_device: dict[int, list[dict]] = defaultdict(list)
    for r in qa.due(session, now.date(), int(rule.threshold), devices):
        if r["device_id"] in devices:
            per_device[r["device_id"]].append(r)
    out = []
    for did, rows in per_device.items():
        key = f"{devices[did]}: "
        if session.scalar(
                select(func.count()).select_from(Alert).join(Study, Study.id == Alert.study_id)
                .where(Alert.rule_id == rule.id, Study.device_id == did,
                       Alert.study_datetime > now - quiet, Alert.study_datetime <= now,
                       Alert.message.startswith(key))):
            continue
        sid = _latest_study(session, did, dt.datetime(2000, 1, 1), now, None)
        items = [f"{qa.LABELS.get(r['kind'], r['kind'])} "
                 + (f"overdue by {-r['days']} days" if r["overdue"] else f"due in {r['days']} days")
                 + f" (due {r['next_due']})" for r in rows]
        out.append({"study_id": sid, "value": float(rows[0]["days"]),
                    "limit_value": rule.threshold, "unit": "d",
                    "message": key + "; ".join(items)})
    return out


def _quarter_start(t: dt.datetime) -> dt.datetime:
    return dt.datetime(t.year, 3 * ((t.month - 1) // 3) + 1, 1)


def _prev_quarter(q: dt.datetime) -> dt.datetime:
    return dt.datetime(q.year - (q.month == 1), (q.month - 4) % 12 + 1, 1)


def _sustained(session: Session, rule: AlertRule, now: dt.datetime) -> list[dict]:
    """Rooms whose median for an exam and age group was ``>= threshold`` × the DRL in each
    of the last two complete quarters (≥ 20 values in each), as the DRL page computes it:
    the trigger for an optimisation review. The reference set is ``metric`` (default the
    national one; a local set's key works too). Once per room, exam, group and quarter."""
    from . import drl as drl_mod
    from . import pack
    from .devices import device_names, overrides, physical_ids
    from .query import conditions, parse

    set_key = rule.metric or pack.default_set(session)
    q2 = _prev_quarter(_quarter_start(now))
    q1 = _prev_quarter(q2)
    base = conditions(parse("origin:local"), now, overrides(session))
    physical, names = physical_ids(session), device_names(session)
    found = []
    for lo, hi in ((q1, q2), (q2, _quarter_start(now))):
        try:
            res = drl_mod.compare(session, [*base, Study.study_datetime >= lo,
                                            Study.study_datetime < hi], set_key,
                                  by_device=True, min_n=SUSTAINED_MIN_N, physical=physical,
                                  names=names)
        except drl_mod.DRLError as e:
            logging.getLogger(__name__).warning("rule %s: DRL comparison not possible: %s",
                                                rule.id, e)
            return []
        found.append({(r["exam"], r["band_label"], r["quantity"], g["device"]): (r, g)
                      for r in res["rows"] for g in r.get("groups", ())
                      if g["device"] and g["n"] >= SUSTAINED_MIN_N and g["ratio"]
                      and g["ratio"] >= rule.threshold})
    label = f"{q2.year}-Q{(q2.month - 1) // 3 + 1}"
    out = []
    for k in sorted(set(found[0]) & set(found[1]), key=str):
        (r, g), (_, g0) = found[1][k], found[0][k]
        exam, band, quantity, did = k
        key = f"{label} {exam} {band or 'all ages'} {quantity} · {g['device_name']}"
        if session.scalar(select(func.count()).select_from(Alert)
                          .where(Alert.rule_id == rule.id, Alert.message.startswith(key + ":"))):
            continue
        f, code_u = SHOWN.get(r["unit"], (1.0, r["unit"]))
        unit = UNITS.get(code_u, code_u)
        out.append({"study_id": _latest_study(session, did, q2, _quarter_start(now), None),
                    "value": g["ratio"], "limit_value": rule.threshold, "unit": None,
                    "message": f"{key}: median {_num(f * g['median'])} {unit} = {g['ratio']:.2f}× "
                               f"DRL {_num(f * r['reference'])} ({g['n']}); quarter before "
                               f"{g0['ratio']:.2f}× ({g0['n']})"})
    return out


DEVICE_CHECKS = {"device_silent": _silent, "device_drift": _drift, "drl_sustained": _sustained,
                 "device_di": _di, "protocol_drift": _protocol_drift, "qa_due": _qa_due}


def evaluate_devices(session: Session, now: dt.datetime | None = None,
                     kinds: Iterable[str] = DEVICE_KINDS) -> Counter:
    """Run the enabled device rules as of ``now``; insert new alerts, refresh open ones."""
    now = now or dt.datetime.now()
    stats: Counter = Counter()
    rules = list(session.scalars(select(AlertRule).where(AlertRule.enabled.is_(True),
                                                         AlertRule.kind.in_(list(kinds)))))
    for rule in rules:
        for h in DEVICE_CHECKS[rule.kind](session, rule, now):
            if h["study_id"] is None:
                continue
            old = session.scalar(select(Alert).filter_by(rule_id=rule.id,
                                                         study_id=h["study_id"]))
            if old is not None:
                if old.status == "open" and old.value != h["value"]:
                    old.value, old.message = h["value"], h["message"][:512]
                    stats["updated"] += 1
                else:
                    stats["kept"] += 1
                continue
            try:
                with session.begin_nested():
                    session.add(Alert(rule_id=rule.id, study_datetime=now,
                                      severity=rule.severity, status="open",
                                      **{**h, "message": h["message"][:512]}))
            except IntegrityError:
                stats["kept"] += 1
                continue
            stats["new"] += 1
            stats[f"new_{rule.severity}"] += 1
    session.flush()
    return stats


def evaluate_devices_range(session: Session, start: dt.datetime, end: dt.datetime | None = None,
                           progress=None) -> Counter:
    """Device rules over history: silence day by day, drift week by week (and at the end)."""
    end = end or dt.datetime.now()
    steps = [start + dt.timedelta(days=d) for d in range(max((end - start).days, 0) + 1)]
    if not steps or steps[-1] < end:
        steps.append(end)
    total: Counter = Counter()
    for i, t in enumerate(steps):
        last = i == len(steps) - 1
        total += evaluate_devices(session, t, DEVICE_KINDS if i % 7 == 0 or last
                                  else ("device_silent",))
        session.commit()
        if progress and (i % 30 == 0 or last):
            progress(f"devices as of {t:%Y-%m-%d}: {total['new']} new alerts")
    return total


# ------------------------------------------------------------------ fluoroscopy thresholds

# Levels the study page draws for fluoroscopy when no enabled rule sets them. Ka,r 1 Gy is the
# notification level of the page only (no rule raises an alert at it).
FLUORO_DEFAULTS = {"dap_gycm2": 250, "kar_gy": 3.0, "kar_notify_gy": 1.0, "cum_kar_gy": 5.0,
                   "cum_dap_gycm2": 500, "cum_weeks": 12}
_FLUORO_RULES = {("threshold", "kar_total", "Gy"): "kar_gy",
                 ("threshold", "dap_total", "Gy.cm2"): "dap_gycm2",
                 ("cumulative", "kar_total", "Gy"): "cum_kar_gy",
                 ("cumulative", "dap_total", "Gy.cm2"): "cum_dap_gycm2"}


def fluoro_thresholds(session: Session) -> dict:
    """The levels the study page shows for RF/XA, taken from the enabled alert rules that apply
    to fluoroscopy, so the page warns where the alerts are raised. A level no rule sets keeps
    its default; ``source`` says which: "rules", "default" or "mixed"."""
    out, from_rules = dict(FLUORO_DEFAULTS), set()
    rules = session.scalars(select(AlertRule).where(AlertRule.enabled.is_(True),
                                                    AlertRule.kind.in_(("threshold", "cumulative"))))
    for r in sorted(rules, key=lambda r: r.threshold):  # the lowest level of each kind is shown
        mods = {m.strip().upper() for m in (r.modality or "").split(",") if m.strip()}
        if mods and not mods & {"RF", "XA"}:
            continue
        name = _FLUORO_RULES.get((r.kind, r.metric, r.unit))
        if name is None or name in from_rules:
            continue
        out[name] = r.threshold
        from_rules.add(name)
        if name == "cum_kar_gy" and r.window_days:
            out["cum_weeks"] = round(r.window_days / 7, 1)
    out["source"] = ("default" if not from_rules else
                     "rules" if from_rules == set(_FLUORO_RULES.values()) else "mixed")
    return out
