"""Which dose source wins: the pure merge rules, without a database."""

import datetime as dt
from types import SimpleNamespace

import pytest

from dozimetrix.ingest.merge import already_processed, improves_header_estimate, plan_merge

T = dt.datetime(2026, 1, 5, 10, 0, 0)


def row(uid=None, source=None, method=None, event_type="spiral", **kw):
    """An event as stored (attributes, like the ORM row)."""
    extra = {"source": source} if source else {}
    if method:
        extra["dlp_method"] = method
    base = dict(event_uid=uid, event_type=event_type, extra_json=extra or None,
                event_datetime=None, dap=None, kvp=None, mas=None, agd=None, laterality=None)
    return SimpleNamespace(**{**base, **kw})


def ev(uid=None, source=None, method=None, event_type="spiral", **kw):
    """An incoming event (dict, as parsed)."""
    extra = {"source": source} if source else {}
    if method:
        extra["dlp_method"] = method
    return {"event_uid": uid, "event_type": event_type, "extra_json": extra, **kw}


# ------------------------------------------------------------------- already processed


@pytest.mark.parametrize("seen, kind, events, expected", [
    (None, "ct_rdsr", [], False),
    ("imported", "ct_rdsr", [], True),
    ("superseded", "header", [], True),
    ("failed", "ct_rdsr", [], False),                       # retried
    ("ignored", "ignored", [], True),                       # still nothing to use
    ("ignored", "dose_page", [], False),                    # a parser learnt it since
    ("imported", "ct_header", [ev(method="count_x_thickness")], True),
    ("imported", "ct_header", [ev(method="z_extent")], False),   # may improve the estimate
    ("imported", "ct_header", [ev(method="legacy_ge_nctdiw")], False),
    ("superseded", "ct_header", [ev(method="z_extent")], True),  # a report covers it
    ("imported", "header", [ev(method="z_extent")], True),       # only CT headers improve
])
def test_already_processed(seen, kind, events, expected):
    assert already_processed(seen, kind, events) is expected


def test_a_header_without_a_method_is_no_improvement():
    assert not improves_header_estimate("ct_header", [ev()])


# ------------------------------------------------------------------- precedence


@pytest.mark.parametrize("kind", ["header", "ct_header"])
@pytest.mark.parametrize("report", ["rdsr", "ocr"])
def test_a_header_after_a_dose_report_is_superseded(kind, report):
    plan = plan_merge([row("s1", source=report)], [ev("s2", source="header")], kind)
    assert plan.superseded and not plan.add and not plan.delete


def test_a_dose_report_after_a_dose_report_is_merged():
    plan = plan_merge([row("e1", source="rdsr")], [ev("e1"), ev("e2")], "ct_rdsr")
    assert not plan.superseded and [e["event_uid"] for e in plan.add] == ["e2"]


@pytest.mark.parametrize("kind", ["ct_rdsr", "proj_rdsr"])
def test_a_dose_report_replaces_the_header_events(kind):
    hdr, rep = row("s1", source="header"), row("e0", source="rdsr")
    plan = plan_merge([hdr, rep], [ev("e1")], kind)
    assert plan.delete == [hdr] and [e["event_uid"] for e in plan.add] == ["e1"]


def test_the_administrations_of_a_pet_ct_outlive_its_ct_dose_report():
    admin = row("rp", source="header", event_type="radiopharmaceutical")
    ct = row("s1", source="header")
    assert plan_merge([admin, ct], [ev("e1")], "ct_rdsr").delete == [ct]
    assert plan_merge([admin, ct], [ev("e1")], "dose_page").delete == [ct]
    # a projection report has no administrations to keep
    assert plan_merge([admin, ct], [ev("e1")], "proj_rdsr").delete == [admin, ct]


def test_a_dose_page_without_events_replaces_nothing():
    assert plan_merge([row("s1", source="header")], [], "dose_page").delete == []


def test_a_replaced_event_uid_can_come_back():
    """The header event's UID is free once the report deletes it."""
    plan = plan_merge([row("s1", source="header")], [ev("s1")], "ct_rdsr")
    assert [e["event_uid"] for e in plan.add] == ["s1"]


# ------------------------------------------------------------------- header estimates


@pytest.mark.parametrize("old, new, upgraded", [
    (None, "z_extent", True),                      # stored before the method was noted
    ("count_x_thickness", "z_extent", True),
    ("count_x_thickness", "legacy_ge_nctdiw", True),
    ("z_extent", "legacy_ge_nctdiw", True),
    ("z_extent", "z_extent", False),
    ("legacy_ge_nctdiw", "z_extent", False),
    ("z_extent", "count_x_thickness", False),
    ("count_x_thickness", None, False),
])
def test_a_better_header_estimate_updates_the_old_one(old, new, upgraded):
    stored = row("s1", source="header", method=old)
    incoming = ev("s1", source="header", method=new, dlp=9.0, ctdivol=10.0, kvp=120)
    plan = plan_merge([stored], [incoming], "ct_header")
    assert bool(plan.update) is upgraded and not plan.add
    if upgraded:
        (target, values), = plan.update
        assert target is stored and values["dlp"] == 9.0 and "kvp" not in values


def test_only_header_events_are_upgraded():
    stored = row("s1", source="dose_page")
    assert not plan_merge([stored], [ev("s1", method="z_extent")], "ct_header").update


# ------------------------------------------------------------------- duplicates


def test_projection_copies_are_one_exposure():
    stored = row("a", source="header", event_datetime=T, dap=0.05, kvp=70)
    copy = ev("b", event_datetime=T.replace(microsecond=400), dap=0.05, kvp=70)
    plan = plan_merge([stored], [copy], "header")
    assert plan.duplicate_exposures == 1 and not plan.add


def test_mammogram_copies_match_on_the_glandular_dose():
    stored = row("a", event_datetime=T, agd=1.2, laterality="L")
    plan = plan_merge([stored], [ev("b", event_datetime=T, agd=1.2, laterality="L"),
                                 ev("c", event_datetime=T, agd=1.2, laterality="R")], "header")
    assert plan.duplicate_exposures == 1 and [e["event_uid"] for e in plan.add] == ["c"]


def test_an_exposure_without_a_dose_is_not_deduplicated():
    plan = plan_merge([row("a", event_datetime=T)], [ev("b", event_datetime=T)], "header")
    assert plan.duplicate_exposures == 0 and len(plan.add) == 1


def test_ct_events_are_not_deduplicated_by_signature():
    plan = plan_merge([row("a", event_datetime=T, dap=1.0)],
                      [ev("b", event_datetime=T, dap=1.0)], "ct_rdsr")
    assert plan.duplicate_exposures == 0 and len(plan.add) == 1


def test_duplicates_within_one_object_count_once():
    a = ev("x", event_datetime=T, dap=0.1)
    plan = plan_merge([], [a, dict(a), ev("y", event_datetime=T, dap=0.1)], "proj_rdsr")
    assert [e["event_uid"] for e in plan.add] == ["x"] and plan.duplicate_exposures == 1


def test_events_are_normalized_before_they_are_added():
    plan = plan_merge([], [ev("x", dap=0)], "ct_rdsr",
                      normalize=lambda e: {**e, "dap": None} if e.get("dap") == 0 else e)
    assert plan.add[0]["dap"] is None
