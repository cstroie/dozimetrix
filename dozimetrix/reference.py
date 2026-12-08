"""Applicable reference value for one CT series: by the study's exam and the patient's group.

* DLP: the national DRL of the active country pack (e.g. OMS 838/2025, per series) for the exam and age group; otherwise
  the European paediatric DRL (RP 185) for the exam and the patient's age (head) or weight
  (body) group.
* CTDIvol: RP 185 (head by age, body by weight); for adults, RP 180.
* Adults (18 years or more) with no national DRL: the European adult DRL (RP 180, most common national value).

A body exam without a weight, or an exam or age without a DRL, has no reference: it is
left out of "% of DRL" charts rather than compared with something that does not apply.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import pack as packs
from . import refcache
from .db.models import (
    Classification,
    Code,
    CodeSystem,
    GroupBand,
    GroupScheme,
    ReferenceSet,
    ReferenceValue,
)
from .stats import BandLookup

EUROPEAN, EUROPEAN_SET, EUROPEAN_LABEL = "ec-rp185", "ec-rp185-2018", "RP 185"
# European adult DRLs (RP 180, most common national values): last resort, adults only
ADULT, ADULT_SET, ADULT_LABEL = "ec-rp180", "ec-rp180-2014", "RP 180"
ADULT_FROM_DAYS = 18 * 365.25


def sources(session: Session) -> list[tuple[str, str, str]]:
    """(code system, DRL set, label) in the order they apply: the pack's national set, if it
    has one, then the European paediatric one, then the European adult one (RP 180)."""
    p = packs.active(session)
    out = [(p.drl_system, p.drl_set, p.drl_label or p.drl_set)] if p.has_national_drl else []
    return out + [(EUROPEAN, EUROPEAN_SET, EUROPEAN_LABEL), (ADULT, ADULT_SET, ADULT_LABEL)]


def _load(session: Session) -> tuple[dict[tuple, list], dict[str, BandLookup]]:
    """(system, exam code, quantity) -> [(scheme key | None, band key | None, value)], and the
    band schemes they use."""
    values: dict[tuple, list] = defaultdict(list)
    bands: dict[str, BandLookup] = {}
    for system, set_key, _label in sources(session):
        rs = session.scalar(select(ReferenceSet).filter_by(key=set_key))
        if rs is None:
            continue
        for rv, code, band, scheme in session.execute(
                select(ReferenceValue, Code.code, GroupBand.key, GroupScheme)
                .join(Code, Code.id == ReferenceValue.exam_code_id)
                .outerjoin(GroupBand, GroupBand.id == ReferenceValue.band_id)
                .outerjoin(GroupScheme, GroupScheme.id == GroupBand.scheme_id)
                .where(ReferenceValue.set_id == rs.id,
                       ReferenceValue.quantity.in_(["dlp", "ctdivol"]))):
            if scheme is not None and scheme.key not in bands:
                bands[scheme.key] = BandLookup(session, scheme.key, scheme.parameter)
            values[(system, code, rv.quantity)].append(
                (scheme.key if scheme else None, band, rv.value))
    return dict(values), bands


class CTReference:
    def __init__(self, session: Session):
        self.session = session
        # the tables are shared between requests and imports (refcache.py); the session is not
        self.sources = sources(session)
        self.systems = [s for s, _, _ in self.sources]
        self.label = {s: lbl for s, _, lbl in self.sources}
        self.values, self.bands = refcache.cached(
            session, f"ct-reference:{packs.active(session).key}", _load)

    def study_codes(self, study_ids: list[int]) -> dict[int, dict[str, str]]:
        out: dict[int, dict[str, str]] = defaultdict(dict)
        for i in range(0, len(study_ids), 5000):
            for sid, system, code in self.session.execute(
                    select(Classification.study_id, CodeSystem.key, Code.code)
                    .join(Code, Code.id == Classification.code_id).join(CodeSystem)
                    .where(Classification.event_id.is_(None),
                           CodeSystem.key.in_(self.systems),
                           Classification.study_id.in_(study_ids[i:i + 5000]))):
                out[sid][system] = code
        return out

    def event_codes(self, event_ids: list[int]) -> dict[int, dict[str, str]]:
        """Series with codes of their own (another region than the study)."""
        out: dict[int, dict[str, str]] = defaultdict(dict)
        for i in range(0, len(event_ids), 5000):
            for eid, system, code in self.session.execute(
                    select(Classification.event_id, CodeSystem.key, Code.code)
                    .join(Code, Code.id == Classification.code_id).join(CodeSystem)
                    .where(CodeSystem.key.in_(self.systems),
                           Classification.event_id.in_(event_ids[i:i + 5000]))):
                out[eid][system] = code
        return out

    def _lookup(self, system, code, quantity, age_days, weight_kg):
        for scheme, band, value in self.values.get((system, code, quantity), ()):
            if scheme is None:
                return value
            lk = self.bands[scheme]
            key = lk(age_days if lk.parameter == "age" else weight_kg)
            if key == band:
                return value
        return None

    def for_series(self, codes: dict[str, str], age_days, weight_kg) -> dict:
        """{'dlp': value, 'ctdivol': value, 'exam': code, 'source': label} (values may be None)."""
        out = {"dlp": None, "ctdivol": None, "exam": None, "source": {}}
        for quantity in ("dlp", "ctdivol"):
            for system in self.systems:
                code = codes.get(system)
                if not code:
                    continue
                if system == ADULT and (age_days is None or age_days < ADULT_FROM_DAYS):
                    continue  # RP 180 values are for adults: never compared with a child's
                v = self._lookup(system, code, quantity, age_days, weight_kg)
                if v is not None:
                    out[quantity] = v
                    out["source"][quantity] = f"{self.label[system]} {code}"
                    out["exam"] = out["exam"] or code
                    break
        return out
