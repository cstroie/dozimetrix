"""Group schemes as lookups: a value (age in days, weight in kg) -> the key of its band.

Shared by statistics, the grid, DRL comparisons and the reports; kept apart from
``stats`` so that ``grid`` (which ``stats`` uses) need not import ``stats`` back."""

from __future__ import annotations

import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import GroupScheme
from .patient_age import Band, band_for_age, band_for_weight


class StatsError(ValueError):
    """A statistics request that cannot be answered (unknown scheme, metric, dimension)."""


BANDS_TTL_S = 30.0  # a scheme edit reaches a long-lived session within this


def load_bands(session: Session, scheme_key: str) -> tuple[str, list[Band]]:
    """A scheme's parameter and bands. Several parts of one request build the same lookups (the
    grid, the radiography bands, the national DRLs), so a session keeps what it loaded for a
    short while: two queries per scheme saved each time."""
    memo = session.info.setdefault("scheme_bands", {})
    hit = memo.get(scheme_key)
    if hit and time.monotonic() - hit[0] < BANDS_TTL_S:
        return hit[1], list(hit[2])
    scheme = session.scalar(select(GroupScheme).filter_by(key=scheme_key))
    if scheme is None:
        raise StatsError(f"unknown group scheme {scheme_key!r}")
    bands = [Band(b.key, b.label, b.lower, b.lower_unit, b.upper, b.upper_unit)
             for b in sorted(scheme.bands, key=lambda b: b.sort_order)]
    memo[scheme_key] = (time.monotonic(), scheme.parameter, bands)
    return scheme.parameter, list(bands)


class BandLookup:
    def __init__(self, session: Session, scheme_key: str, parameter: str):
        param, self.bands = load_bands(session, scheme_key)
        if param != parameter:
            raise StatsError(f"scheme {scheme_key!r} groups by {param}, not {parameter}")
        self.parameter = parameter
        self.order = {b.key: i for i, b in enumerate(self.bands)}
        self.label = {b.key: b.label for b in self.bands}
        self._memo: dict = {}

    def __call__(self, value) -> str | None:
        if value is None:
            return None
        if value in self._memo:
            return self._memo[value]
        if self.parameter == "age":
            b = band_for_age(self.bands, days=int(value))
        else:
            b = band_for_weight(self.bands, float(value)) if value > 0 else None
        self._memo[value] = b.key if b else None
        return self._memo[value]
