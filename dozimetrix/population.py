"""Who the site examines: children only, adults only, or both (``app_setting`` key ``population``).

* ``paediatric``: a children's hospital; age groups are the national DRL groups (or RP 185);
* ``mixed`` (the default): children and adults; the extended groups add an adult band;
* ``adult``: no children; paediatric-only pages and checks are hidden (the ICRP 135 / RP 185
  grid, growth-chart weight checks, the national paediatric survey) and age grouping has a
  single adult band.

It changes defaults and what is shown, never stored data.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from . import pack, refcache, settings_keys

KEY = settings_keys.POPULATION
CHOICES = ("paediatric", "mixed", "adult")
DEFAULT = "mixed"


def _stored(session: Session) -> str:
    from .db.models import AppSetting

    row = session.get(AppSetting, KEY)
    v = row.value if row else None
    return v if v in CHOICES else DEFAULT


def get(session: Session) -> str:
    return refcache.cached(session, "population", _stored)


def set_(session: Session, value: str) -> str:
    from .db.models import AppSetting

    if value not in CHOICES:
        raise ValueError(f"population is one of {', '.join(CHOICES)}")
    row = session.get(AppSetting, KEY) or AppSetting(key=KEY)
    row.value = value
    session.merge(row)
    session.flush()
    refcache.clear()
    return value


def has_children(session: Session) -> bool:
    return get(session) != "adult"


def age_scheme(session: Session) -> str:
    """The age groups dose statistics are split by, unless asked for others."""
    pop = get(session)
    if pop == "paediatric":
        return pack.active(session).age_scheme or "rp185-head-age"
    if pop == "mixed" and pack.active(session).age_scheme:
        return pack.active(session).age_scheme
    return "ext-head-age"  # up to 18 y in the RP 185 groups, then one adult group
