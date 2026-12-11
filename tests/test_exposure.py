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
    assert out.getvalue().decode("utf-8-sig").startswith("room,protocol,size_band,exposures")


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
    low, calc, rare = rows = [{}, {}, {}]
    _stand_in_di(session, cur, cur.events, rows)
    assert low["mas_index"]["value"] == -6.5 and low["mas_index"]["n"] == 26
    assert low["mas_index"]["outlier"]
    assert calc["deviation_index"] == 0.0 and calc["deviation_index_source"] == "calculated"
    assert "mas_index" not in rare  # too little history to judge by
    # the rule itself lives in the domain layer, not in the API's row shaping
    mi = exposure.mas_indices(session, cur, cur.events)
    assert cur.events[2].id not in mi and mi[cur.events[0].id]["median_mas"] == 4.0


def test_mas_indices_query_once_per_protocol_and_band(session):
    from sqlalchemy import event

    from dozimetrix.db.models import ExposureBand

    dev = Device(display_name="DR 3", identity_key="ei-3", is_local=True)
    session.add(dev)
    session.flush()
    cur = Study(study_uid="q.cur", device_id=dev.id, modality="DX", study_datetime=WHEN,
                source_kind="test", events=[Event(protocol="Torace PA", mas=m)
                                            for m in (1.0, 2.0, 3.0, 4.0)])
    session.add(cur)
    session.flush()
    for e in cur.events:
        session.add(ExposureBand(event_id=e.id, study_id=cur.id, projection="PA", weight_eu="w2"))
    session.flush()
    statements = []
    engine = session.get_bind()
    listen = lambda *a: statements.append(a[2])  # noqa: E731
    event.listen(engine, "before_cursor_execute", listen)
    try:
        exposure.mas_indices(session, cur, cur.events)
    finally:
        event.remove(engine, "before_cursor_execute", listen)
    assert len(statements) == 2  # the bands, then one history for the four exposures


def _room(session, name, events, when=WHEN):
    dev = Device(display_name=name, identity_key=f"ei-{name}", is_local=True)
    session.add(dev)
    session.flush()
    for i, e in enumerate(events):
        session.add(Study(study_uid=f"{name}.{i}", device_id=dev.id, modality="DX",
                          study_datetime=e.pop("when", when), source_kind="test",
                          events=[Event(**e)]))
    session.flush()
    return dev


def test_every_kind_of_indicator_and_the_room_target_setup(session):
    since = [Study.study_datetime >= WHEN - dt.timedelta(days=120)]
    # no target (Siemens mobile: DI 0 with target 0): the EI against the room's usual
    _room(session, "Mobile", [{"protocol": "Torace AP", "exposure_index": 400.0 if i < 22 else 1700.0,
                               "target_exposure_index": 0.0, "deviation_index": 0.0}
                              for i in range(24)])
    # one target for every protocol (a vendor default)
    _room(session, "Single", [{"protocol": p, "exposure_index": 500.0,
                               "target_exposure_index": 250.0} for p in ("Torace AP", "Cap", "Bazin")])
    # GE: the DEI kept at import, DI against the centre of its limits
    _room(session, "GE", [{"protocol": "Mana", "extra_json": {"ge": {"dei": 0.72,
                                                                   "dei_limits": [0.41, 1.24]}}},
                          {"protocol": "Coloana", "extra_json": {"ge": {"dei": 0.2,
                                                                      "dei_limits": [-1, -1]}}}])
    rep = exposure.build(session, since)
    rooms = {r["device"]: r for r in rep["rooms"]}
    assert rooms["Mobile"]["source"] == "ei_only" and rooms["Mobile"]["target_setup"] == "none"
    assert rooms["Mobile"]["median_di"] is None and rooms["Mobile"]["with_indicator"] == 24
    assert rooms["Single"]["target_setup"] == "single" and rooms["Single"]["single_target"] == 250
    assert rooms["Single"]["median_di"] == 3.01
    assert rooms["GE"]["source"] == "ge_dei" and rooms["GE"]["target_setup"] == "ge_limits"
    assert rooms["GE"]["with_di"] == 1  # the protocol without limits has no DI
    mob = next(r for r in rep["rows"] if r["device"] == "Mobile")
    assert mob["median_di"] is None and mob["outside_pct"] is None and mob["ei_median"] == 400.0
    assert mob["tails_vs"] == "usual" and mob["tail_hi_pct"] == round(100 * 2 / 24, 1)
    assert mob["within1_pct"] == round(100 * 22 / 24, 1) and mob["spread_db"] == 0.0


def test_a_group_drifting_month_on_month_is_flagged(session):
    evs = [{"protocol": "Torace AP", "exposure_index": 300.0, "target_exposure_index": 300.0,
            "when": WHEN - dt.timedelta(days=60)} for _ in range(12)]
    evs += [{"protocol": "Torace AP", "exposure_index": 450.0, "target_exposure_index": 300.0,
             "when": WHEN} for _ in range(12)]
    _room(session, "Drift", evs)
    rep = exposure.build(session, [Study.study_datetime >= WHEN - dt.timedelta(days=120)])
    row = next(r for r in rep["rows"] if r["device"] == "Drift")
    assert row["drift"] and row["drift_db"] == 1.76 and row["tails_vs"] == "target"
    assert row["target_vs_usual_db"] is not None


def test_repair_empties_the_dis_of_exposures_without_a_target(session, tmp_path):
    import json

    from sqlalchemy import select

    from dozimetrix.maintenance import repair_target0_di

    dev = _room(session, "Fix", [{"protocol": "Torace AP", "exposure_index": 400.0,
                                  "target_exposure_index": 0.0, "deviation_index": 0.0},
                                 {"protocol": "Torace AP", "exposure_index": 500.0,
                                  "target_exposure_index": 250.0, "deviation_index": 3.0}])
    dry = repair_target0_di(session)
    assert dry["per_device"].get(dev.id) == 1 and "undo" not in dry
    undo = tmp_path / "undo.jsonl"
    done = repair_target0_di(session, str(undo))
    lines = [json.loads(x) for x in undo.read_text().splitlines()]
    assert done["events"] == len(lines) and any(x["deviation_index"] == 0.0 for x in lines)
    assert oct(undo.stat().st_mode & 0o777) == "0o600"
    left = session.scalars(select(Event.deviation_index).join(Study)
                           .where(Study.device_id == dev.id)).all()
    assert sorted(x for x in left if x is not None) == [3.0] and None in left


def test_proposed_targets_sheet(session):
    _room(session, "Sheet", [{"protocol": "Torace AP", "exposure_index": 410.0 + i,
                              "target_exposure_index": 250.0} for i in range(22)]
          + [{"protocol": "Cap", "exposure_index": 200.0, "target_exposure_index": 250.0}])
    rep = exposure.build(session, [Study.study_datetime >= WHEN - dt.timedelta(days=1)])
    out = io.BytesIO()
    exposure.write_targets_csv(rep, out)
    lines = out.getvalue().decode("utf-8-sig").splitlines()
    assert lines[0].startswith("room,protocol,size_band,indicator,exposures,usual_ei")
    row = next(x for x in lines if x.startswith("Sheet,torace ap"))
    assert ",420.0," in row and "factory default" in row  # proposed: 2 significant figures
    assert not any(x.startswith("Sheet,cap") for x in lines)  # too few for a target


def test_a_placeholder_di_is_not_a_measurement(session):
    """A room sending −21474836.48 (INT_MIN / 100) must not reach the P5 or the share outside."""
    from sqlalchemy import select

    from dozimetrix.maintenance import repair_target0_di
    from dozimetrix.stats import METRICS

    assert exposure.stored_di(-21474836.48, 250.0) is None
    assert exposure.stored_di(-450.0, 250.0) is None and exposure.stored_di(-21.0, 250.0) == -21.0
    assert exposure.deviation_index(None, 1e-6, 250.0) is None
    dev = _room(session, "Sentinel", [{"protocol": "Torace AP", "exposure_index": 300.0,
                                       "target_exposure_index": 250.0,
                                       "deviation_index": -21474836.48}]
                + [{"protocol": "Torace AP", "exposure_index": 300.0,
                    "target_exposure_index": 250.0, "deviation_index": 0.8}] * 3)
    rep = exposure.build(session, [Study.device_id == dev.id])
    row = rep["rows"][0]
    assert row["p5_di"] > 0.7 and row["outside_pct"] == 0.0
    di = METRICS["di"].column
    vals = session.scalars(select(di).select_from(Event).join(Study)
                           .where(Study.device_id == dev.id)).all()
    assert sorted(v for v in vals if v is not None) == [0.8] * 3
    assert repair_target0_di(session)["per_device"].get(dev.id) == 1
