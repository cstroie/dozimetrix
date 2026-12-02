"""Overview feed health: studies per day per local device."""

import datetime as dt

from dozimetrix.api.data import feeds
from dozimetrix.db.models import Device, Study

NOW = dt.datetime(2026, 12, 2, 12, 0)


def test_decommissioned_devices_are_not_feeds(session):
    live = Device(display_name="CT live", identity_key="f-1", is_local=True, n_studies=5,
                  last_study_at=NOW - dt.timedelta(hours=1))
    gone = Device(display_name="CT old", identity_key="f-2", is_local=True, n_studies=500,
                  last_study_at=NOW - dt.timedelta(days=90), decommissioned=True)
    session.add_all([live, gone])
    session.flush()
    alias = Device(display_name="CT old alias", identity_key="f-3", is_local=True, n_studies=7,
                   merged_into_id=gone.id)
    session.add(alias)
    session.add(Study(study_uid="f.1", device_id=live.id, modality="CT", source_kind="test",
                      study_datetime=NOW - dt.timedelta(hours=1)))
    session.flush()
    names = [f["name"] for f in feeds(session, NOW)]
    assert names == ["CT live"]  # the old CT and its alias are gone, the live one stays
