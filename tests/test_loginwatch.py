"""Brute-force watch: one message when sign-ins fail in bulk, none again for an hour."""

import datetime as dt

import pytest

from dozimetrix import loginwatch
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import AuditLog
from dozimetrix.db.session import make_engine, make_sessionmaker
from dozimetrix.notify import NotifySettings

NOW = dt.datetime(2026, 12, 13, 12, 0)


@pytest.fixture()
def session(tmp_path):
    url = f"sqlite:///{tmp_path / 'w.sqlite3'}"
    upgrade(url)
    with make_sessionmaker(make_engine(url))() as s:
        yield s


def _fail(session, n, action="login_failed", at=NOW, addr="10.0.0."):
    session.add_all([AuditLog(action=action, target="h:000000000000", at=at,
                              remote_addr=f"{addr}{i % 3}") for i in range(n)])
    session.flush()


def test_a_burst_sends_one_message_then_waits(session):
    cfg = NotifySettings(ntfy_url="https://ntfy.example/x", base_url="https://dose.example")
    got = []
    senders = {"ntfy": lambda c, m: got.append(m)}
    _fail(session, 10)
    assert loginwatch.check(session, cfg, NOW, senders) is None  # below the threshold
    _fail(session, 25)
    out = loginwatch.check(session, cfg, NOW, senders)
    assert out["counts"] == {"failed": 35, "throttled": 0, "addresses": 3}
    assert len(got) == 1 and got[0].link == "https://dose.example/audit.html"
    assert "h:" not in got[0].body and "10.0.0" not in got[0].body  # counts only
    _fail(session, 40)
    assert loginwatch.check(session, cfg, NOW + dt.timedelta(minutes=30), senders) is None
    assert len(got) == 1


def test_a_throttle_lock_is_enough(session):
    cfg = NotifySettings(ntfy_url="https://ntfy.example/x")
    got = []
    _fail(session, 1, action="login_throttled")
    assert loginwatch.check(session, cfg, NOW, {"ntfy": lambda c, m: got.append(m)})
    assert len(got) == 1


def test_old_failures_and_no_channel_send_nothing(session):
    _fail(session, 50, at=NOW - dt.timedelta(hours=2))
    cfg = NotifySettings(ntfy_url="https://ntfy.example/x")
    assert loginwatch.check(session, cfg, NOW, {"ntfy": lambda c, m: 1 / 0}) is None
    _fail(session, 50)
    assert loginwatch.check(session, NotifySettings(), NOW) is None


def test_rows_timed_by_the_database_are_counted(session):
    """Audit rows take their time from the database (UTC on SQLite): the window must too."""
    session.add_all([AuditLog(action="login_failed", target="x", remote_addr="10.0.0.1")
                     for _ in range(31)])
    session.flush()
    got = []
    cfg = NotifySettings(ntfy_url="https://ntfy.example/x")
    assert loginwatch.check(session, cfg, senders={"ntfy": lambda c, m: got.append(m)})
    assert len(got) == 1
