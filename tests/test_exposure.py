"""Exposure index report: DI per room and protocol."""

import datetime as dt
import io

from dozimetrix.db.models import Device, Event, Study
from dozimetrix.reports import exposure

WHEN = dt.datetime(2026, 10, 5, 9, 0)


def test_di_per_room_and_protocol(session):
    dev = Device(display_name="DR 1", identity_key="ei-1", is_local=True)
    session.add(dev)
    session.flush()
    events = ([Event(protocol="Torace PA", deviation_index=0.1, exposure_index=300,
                     target_exposure_index=300)] * 8
              + [Event(protocol="Torace PA N", exposure_index=700, target_exposure_index=300),
                 Event(protocol="Torace PA", deviation_index=-3.0, target_exposure_index=250),
                 Event(protocol="Cap", dap=0.1),  # no EI at all: left out
                 Event(protocol="Topogram", is_localizer=True, deviation_index=9.0)])
    s = Study(study_uid="ei.1", device_id=dev.id, modality="DX", study_datetime=WHEN,
              source_kind="test")
    s.events = [Event(**{c.key: getattr(e, c.key) for c in e.__table__.columns
                         if c.key not in ("id", "study_id") and getattr(e, c.key) is not None})
                for e in events]
    session.add(s)
    session.flush()
    rep = exposure.build(session, [Study.study_datetime >= WHEN - dt.timedelta(days=1)])
    assert rep["exposures"] == 10 and rep["outside"] == 2
    row = rep["rows"][0]
    assert (row["device"], row["protocol"], row["n"]) == ("DR 1", "torace pa", 10)
    assert (row["above_pct"], row["below_pct"], row["outside_pct"]) == (10.0, 10.0, 20.0)
    assert row["targets_differ"] and row["target_ei"] in (300, 250, 300.0)
    out = io.BytesIO()
    exposure.write_csv(rep, out)
    assert out.getvalue().decode("utf-8-sig").startswith("room,protocol,exposures")


def test_stand_in_di_when_the_device_sends_none(session):
    from sqlalchemy import select

    from dozimetrix.api.data import _stand_in_di
    from dozimetrix.db.models import ExposureBand

    dev = Device(display_name="DR 2", identity_key="ei-2", is_local=True)
    session.add(dev)
    session.flush()
    for i in range(25):  # the history: median 4 mAs
        session.add(Study(study_uid=f"h.{i}", device_id=dev.id, modality="DX",
                          study_datetime=WHEN - dt.timedelta(days=i + 1), source_kind="test",
                          events=[Event(protocol="Torace PA", mas=4.0)]))
    cur = Study(study_uid="cur", device_id=dev.id, modality="DX", study_datetime=WHEN,
                source_kind="test",
                events=[Event(protocol="Torace PA", mas=0.9),
                        Event(protocol="Torace PA", mas=4.0, exposure_index=300,
                              target_exposure_index=300),
                        Event(protocol="Rare", mas=1.0)])
    session.add(cur)
    session.flush()
    for st in session.scalars(select(Study).where(Study.study_uid.like("h.%"))):
        for ev in st.events:  # the history: 25 in the patient's band, plus one 20 mAs in another
            session.add(ExposureBand(event_id=ev.id, study_id=st.id, projection="PA",
                                     weight_eu="w2"))
    other = Study(study_uid="h.other", device_id=dev.id, modality="DX", source_kind="test",
                  study_datetime=WHEN - dt.timedelta(days=2),
                  events=[Event(protocol="Torace PA", mas=20.0)])
    session.add(other)
    session.flush()
    session.add(ExposureBand(event_id=other.events[0].id, study_id=other.id, projection="PA",
                             weight_eu="w5"))
    for e in cur.events:
        session.add(ExposureBand(event_id=e.id, study_id=cur.id, projection="PA", weight_eu="w2"))
    session.flush()
    low, calc, rare = (({}, e) for e in cur.events)
    _stand_in_di(session, cur, low[1], low[0])
    _stand_in_di(session, cur, calc[1], calc[0])
    _stand_in_di(session, cur, rare[1], rare[0])
    assert low[0]["mas_index"]["value"] == -6.5 and low[0]["mas_index"]["n"] == 26
    assert low[0]["mas_index"]["outlier"]
    assert calc[0]["deviation_index"] == 0.0 and calc[0]["deviation_index_source"] == "calculated"
    assert "mas_index" not in rare[0]  # too little history to judge by
    # the rule itself lives in the domain layer, not in the API's row shaping
    assert exposure.mas_index(session, cur, cur.events[2]) is None
    assert exposure.mas_index(session, cur, cur.events[0])["median_mas"] == 4.0
