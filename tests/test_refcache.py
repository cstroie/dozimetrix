"""The shared reference tables (refcache.py) and the one-device name lookup."""

from dozimetrix import refcache
from dozimetrix.db.models import AuditLog, Device
from dozimetrix.devices import device_name, device_names


def test_reused_until_an_audited_change(session):
    built = []

    def build(s):
        built.append(1)
        return len(built)

    assert refcache.cached(session, "t", build) == 1
    assert refcache.cached(session, "t", build) == 1  # fresh: not built again
    session.add(AuditLog(action="drl.local.adopt", target="x"))
    session.flush()
    assert refcache.cached(session, "t", build) == 2  # a change through the UI: rebuilt


def test_expires_after_ttl(session, monkeypatch):
    calls = []
    refcache.cached(session, "t2", lambda s: calls.append(1))
    monkeypatch.setattr(refcache, "TTL", 0.0)
    refcache.cached(session, "t2", lambda s: calls.append(1))
    assert len(calls) == 2


def test_device_name_matches_device_names(session):
    main = Device(display_name="CT 1", identity_key="rc-1", is_local=True)
    bare = Device(identity_key="rc-3", is_local=True, station_name="CTSTN")
    session.add_all([main, bare])
    session.flush()
    alias = Device(display_name="old", identity_key="rc-2", is_local=True,
                   merged_into_id=main.id)
    session.add(alias)
    session.flush()
    names = device_names(session)
    for d in (main, alias, bare):
        assert device_name(session, d) == names[d.id]
