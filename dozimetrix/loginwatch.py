"""Brute-force watch: tell the administrators when sign-ins fail in bulk.

The throttle (api/hardening.py) refuses an address or a name after a few failures; it does
not tell anyone. This reads the audit log: when the last ``WINDOW`` holds ``THRESHOLD``
failed sign-ins, or any throttle lock (``login_throttled``), one message goes out through the
alert channels (e-mail, ntfy), then none for ``COOLDOWN``. The message carries counts only:
no names (a typed name may be a password) and no addresses (they are on the audit page).

Run with the alert notifications: every 30 s by the receiver, and by ``dozimetrix alerts
notify``.
"""

from __future__ import annotations

import datetime as dt
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import settings_keys
from .db.models import AppSetting, AuditLog

log = logging.getLogger(__name__)

KEY = settings_keys.LOGINWATCH
WINDOW = dt.timedelta(minutes=15)
COOLDOWN = dt.timedelta(hours=1)
THRESHOLD = 30  # failed sign-ins in WINDOW, from any address


def counts(session: Session, since: dt.datetime) -> dict:
    rows = session.execute(
        select(AuditLog.action, func.count(), func.count(func.distinct(AuditLog.remote_addr)))
        .where(AuditLog.at >= since, AuditLog.action.in_(("login_failed", "login_throttled")))
        .group_by(AuditLog.action)).all()
    out = {"failed": 0, "throttled": 0, "addresses": 0}
    for action, n, addrs in rows:
        out["failed" if action == "login_failed" else "throttled"] = n
        if action == "login_failed":
            out["addresses"] = addrs
    return out


def check(session: Session, cfg, now: dt.datetime | None = None,
          senders: dict | None = None) -> dict | None:
    """Send one message if the window looks like an attack; returns what was sent, or None.
    The caller commits."""
    from . import notify

    if not cfg.channels:
        return None
    # the database's clock: audit rows get their time from it (UTC on SQLite, local on MariaDB)
    now = now or session.scalar(select(func.now()))
    if isinstance(now, str):  # a driver that does not parse it
        now = dt.datetime.fromisoformat(now)
    row = session.get(AppSetting, KEY)
    state = dict(row.value or {}) if row else {}
    last = state.get("sent_at")
    if last and now - dt.datetime.fromisoformat(last) < COOLDOWN:
        return None
    c = counts(session, now - WINDOW)
    if c["failed"] < THRESHOLD and not c["throttled"]:
        return None
    minutes = int(WINDOW.total_seconds() // 60)
    body = (f"In the last {minutes} minutes: {c['failed']} failed sign-ins from "
            f"{c['addresses']} address(es); {c['throttled']} time(s) an address or a name "
            f"reached the limit and was refused for {minutes} minutes.\n\n"
            f"The audit log (action login_) shows the addresses and the times. If this is "
            f"not a user who forgot a password, check the reverse proxy's access log and "
            f"consider blocking the addresses there.")
    link = f"{cfg.base_url.rstrip('/')}/audit.html" if cfg.base_url else None
    m = notify.Message("[Dozimetrix] Many failed sign-ins", body, link, c["failed"] >= THRESHOLD)
    sent, errors = [], {}
    for ch in cfg.channels:
        try:
            (senders or notify.SENDERS)[ch](cfg, m)
            sent.append(ch)
        except Exception as e:  # noqa: BLE001 – recorded; the other channel still goes
            errors[ch] = str(e)[:200]
            log.warning("loginwatch: %s failed: %s", ch, e)
    # recorded even when a channel failed: a retry every 30 s would flood the other one
    value = {"sent_at": now.isoformat(timespec="seconds"), "counts": c, "channels": sent,
             "errors": errors}
    if row is None:
        session.add(AppSetting(key=KEY, value=value))
    else:
        row.value = value
    return value
