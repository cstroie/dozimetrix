"""A process-wide cache of the small reference tables that every study page and every imported
study's quality check would otherwise load again: the DRL values, the band schemes.

An entry holds data only (never a session) and is good while no change has been made through the
UI or the command line (the newest audit-log entry, as in api/resultcache.py), and for at most
``TTL`` seconds, so a change that writes no audit entry (seeds loaded by another process) shows
within that time. Checking freshness is one indexed query, in place of the tables' own.
"""

from __future__ import annotations

import threading
import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db.models import AuditLog

TTL = 300.0

_items: dict[str, tuple[int | None, float, object]] = {}
_lock = threading.Lock()


def version(session: Session) -> int | None:
    return session.scalar(select(func.max(AuditLog.id)))


def cached(session: Session, name: str, build):
    """``build(session)``, or its result from an earlier call while still fresh."""
    v, now = version(session), time.monotonic()
    with _lock:
        hit = _items.get(name)
    if hit is not None and hit[0] == v and now - hit[1] < TTL:
        return hit[2]
    value = build(session)
    with _lock:
        _items[name] = (v, now, value)
    return value


def band_lookup(session: Session, scheme_key: str, parameter: str):
    """A shared BandLookup for a band scheme (its memo only ever caches pure results)."""
    from .stats import BandLookup

    return cached(session, f"bands:{scheme_key}:{parameter}",
                  lambda s: BandLookup(s, scheme_key, parameter))


def clear() -> None:
    with _lock:
        _items.clear()
