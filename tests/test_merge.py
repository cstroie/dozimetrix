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


# ------------------------------------------------------------------- reconstructions
# Shaped on a real case (Siemens, head and neck, one spiral; no Irradiation Event UID in the
# image headers): three axial reconstructions of one scan, tube current modulated. The
# scanner's dose report: CTDIvol 48.95 mGy, 302.4 mm, DLP 1480.4 mGy.cm.

from dozimetrix.ingest.parse import ct_estimate  # noqa: E402

FOR = "9.9.1"
RECONS = [  # series, kernel, slice (mm), first and last z, CTDIvol at either end
    ("s2", "H32s", 5.0, (-597.0, -327.0), (94.41, 14.57), ("19:46:04.3", "19:46:42.4")),
    ("s3", "H31s", 3.0, (-601.6, -319.6), (101.99, 14.57), ("19:46:04.2", "19:46:43.3")),
    ("s4", "H90s", 1.5, (-601.6, -319.6), (101.99, 14.57), ("19:46:04.2", "19:46:43.5")),
]


def recon(uid, kernel, thick, z, ctdi, times, *, frame=FOR, acq=2, kvp=130.0, ieu=None,
          day="2026-01-05"):
    """A ct_header event as the parser makes it."""
    member = {"series_uid": uid, "kernel": kernel, "thickness_mm": thick, "z": list(z),
              "ctdivol": list(ctdi)}
    est = ct_estimate([member], 19.2, True)
    return {"event_uid": uid, "event_type": "spiral", "kvp": kvp, "pitch": 0.55,
            "collimation_mm": 19.2, "ctdivol": est["ctdivol"], "dlp": est["dlp"],
            "scan_length_mm": est["scan_length_mm"],
            "extra_json": {"source": "header", "dlp_method": "z_extent",
                           "irradiation_event_uids": ieu, "frame_of_reference_uid": frame,
                           "acquisition_number": acq, "data_collection_diameter_mm": 500.084,
                           "z_range": sorted(z),
                           "acquisition_time_range": [f"{day}T{t}" for t in times],
                           "reconstructions": [member]}}


def stored(ev):
    return SimpleNamespace(**{"event_datetime": None, "dap": None, "mas": None, "agd": None,
                              "laterality": None, **ev})


def ingest(events):
    """Each series arrives as its own object; fold the plan back like Store does."""
    db = []
    for ev in events:
        plan = plan_merge(db, [ev], "ct_header")
        for old, values in plan.update:
            for k, v in values.items():
                setattr(old, k, v)
        db += [stored(e) for e in plan.add]
    return db


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 2)])
def test_reconstructions_of_one_scan_are_one_irradiation(order):
    db = ingest([recon(*RECONS[i]) for i in order])
    assert len(db) == 1
    (scan,) = db
    assert sorted(m["series_uid"] for m in scan.extra_json["reconstructions"]) == \
        ["s2", "s3", "s4"]
    assert scan.scan_length_mm == pytest.approx(298.4, abs=0.5)  # report: 302.4
    assert scan.dlp == pytest.approx(1480.4, rel=0.2)  # was 3 x (first image x length)


def test_a_series_read_again_replaces_its_own_member():
    db = ingest([recon(*RECONS[0]), recon(*RECONS[1]), recon(*RECONS[1])])
    assert len(db) == 1 and len(db[0].extra_json["reconstructions"]) == 2


def test_the_plan_does_not_change_the_stored_extra_json():
    db = ingest([recon(*RECONS[0])])
    before = db[0].extra_json
    (_, values), = plan_merge(db, [recon(*RECONS[1])], "ct_header").update
    assert values["extra_json"] is not before and len(before["reconstructions"]) == 1


@pytest.mark.parametrize("change", [
    {"acq": 3},                         # another acquisition (e.g. after contrast)
    {"frame": None},                    # nothing ties them to one frame of reference
    {"frame": "9.9.2"},
    {"kvp": 100.0},                     # dual energy: simultaneous, different tube voltage
    {"day": "2026-01-06"},              # same everything, another time
])
def test_separate_irradiations_stay_separate(change):
    a = recon(*RECONS[0], frame=None) if change.get("frame", FOR) is None else recon(*RECONS[0])
    b = recon(*RECONS[1], **change)
    assert len(ingest([a, b])) == 2


def test_series_of_different_lengths_overlap_or_not():
    head = recon("h", "H31s", 3.0, (-600.0, -450.0), (90.0, 40.0), ("10:00:00", "10:00:20"))
    neck = recon("n", "H31s", 3.0, (-460.0, -320.0), (40.0, 15.0), ("10:00:19", "10:00:40"))
    apart = recon("x", "H31s", 3.0, (-300.0, -200.0), (40.0, 15.0), ("10:00:19", "10:00:40"))
    assert len(ingest([head, neck])) == 1
    assert len(ingest([head, apart])) == 2


def test_the_irradiation_event_uid_decides_when_both_have_one():
    a = recon(*RECONS[0], ieu=["7.1"])
    same = recon(*RECONS[1], ieu=["7.1"], frame=None, acq=None)  # nothing else needed
    other = recon(*RECONS[2], ieu=["7.2"])  # all else equal, but another irradiation
    assert len(ingest([a, same])) == 1
    assert len(ingest([a, other])) == 2


def test_localizers_are_never_folded():
    a, b = recon(*RECONS[0]), recon(*RECONS[1])
    a["event_type"] = b["event_type"] = "localizer"
    assert len(ingest([a, b])) == 2


def test_header_events_stored_before_are_never_folded():
    old = row("s2", source="header", method="z_extent", kvp=130.0, pitch=0.55,
              collimation_mm=19.2)
    plan = plan_merge([old], [recon(*RECONS[1])], "ct_header")
    assert not plan.update and len(plan.add) == 1


def test_estimate_of_one_irradiation():
    est = ct_estimate([{"z": [0.0, 100.0], "thickness_mm": 2.0, "ctdivol": [30.0, 10.0]},
                       {"z": [50.0, 150.0], "thickness_mm": 4.0, "ctdivol": [20.0]},
                       {"z": None, "ctdivol": [20.0]}], collimation=10.0, spiral=True)
    assert est["recon_length_mm"] == pytest.approx(153.0)  # -1 .. 152
    assert est["overrange_mm"] == pytest.approx(7.0)
    assert est["ctdivol"] == pytest.approx(20.0)
    assert est["dlp"] == pytest.approx(20.0 * 160.0 / 10)


def test_a_folded_irradiation_keeps_its_calibration():
    cal = {"ctdivol": 1.2, "length": 1.1, "basis": "test"}
    a, b = recon(*RECONS[0]), recon(*RECONS[1])
    a["extra_json"]["calibration"] = b["extra_json"]["calibration"] = cal
    (scan,) = ingest([a, b])
    raw = ingest([recon(*RECONS[0]), recon(*RECONS[1])])[0]
    assert scan.ctdivol == pytest.approx(raw.ctdivol * 1.2)
    assert scan.scan_length_mm == pytest.approx(raw.scan_length_mm * 1.1)
