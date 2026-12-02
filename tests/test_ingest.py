"""DICOM parsing and idempotent storage on synthetic objects."""

import hashlib

import pytest
from sqlalchemy import func, select

from dozimetrix.db.models import Device, Event, IngestedObject, Patient, Study
from dozimetrix.ingest.identity import device_key
from dozimetrix.ingest.parse import parse
from dozimetrix.ingest.store import Store
from tests import dicom_factory as f

SECRET = b"t" * 32
MG_PRES = "1.2.840.10008.5.1.4.1.1.1.2"


# ------------------------------------------------------------------------------ parsing


def test_ct_rdsr_values_and_units():
    p = parse(f.ct_rdsr(dlp_unit="mGy*cm"))  # non-UCUM unit seen on a real scanner
    assert p.kind == "ct_rdsr" and p.study["modality"] == "CT"
    loc, spiral = p.events
    assert loc["is_localizer"] and loc["event_type"] == "localizer"
    assert spiral["event_type"] == "spiral" and spiral["dlp"] == 820.0
    assert spiral["ct_phantom_cm"] == 16 and spiral["scan_length_mm"] == 180.0  # cm -> mm
    assert spiral["kvp"] == 120 and spiral["ma"] == 200 and spiral["pitch"] == 0.9
    assert not spiral["dose_check_alert"]
    assert p.device["device_observer_uid"] == "9.9.9"


def test_dose_check_alert_only_when_raised():
    assert parse(f.ct_rdsr(alert_raised=True)).events[1]["dose_check_alert"]
    # CT Dose Check notification (TID 10015): configured value, forward estimate, reason
    ev = parse(f.ct_rdsr(notification={"notify_dlp": 1000, "fwd_dlp": 1350.5,
                                       "reason": "trauma"})).events[1]
    assert ev["dose_check_notification"] and not ev["dose_check_alert"]
    assert ev["extra_json"]["dose_check"] == {"notify_dlp": 1000.0, "fwd_dlp": 1350.5,
                                              "reason": "trauma"}
    # a configured value alone is a setting, not a notification
    quiet = parse(f.ct_rdsr(notification={"notify_dlp": 1000})).events[1]
    assert not quiet["dose_check_notification"]
    assert "dose_check" not in parse(f.ct_rdsr()).events[1]["extra_json"]


def test_dose_report_inside_secondary_capture_is_recognised():
    p = parse(f.ct_rdsr(sop_class=f.SC))
    assert p.kind == "ct_rdsr" and len(p.events) == 2


def test_projection_rdsr():
    p = parse(f.proj_rdsr())
    fl, acq = p.events
    assert p.kind == "proj_rdsr" and p.study["modality"] == "RF"
    assert fl["event_type"] == "fluoro" and fl["fluoro_time_s"] == 30
    assert fl["dap"] == pytest.approx(0.2)  # 2 dGy·cm² -> 0.2 Gy·cm²
    assert fl["rp_dose"] == pytest.approx(0.005)  # 5 mGy -> Gy
    assert fl["filter_cu_mm"] == 0.1 and fl["plane"] == "A" and acq["plane"] == "B"


def test_dx_header():
    p = parse(f.dx_image(manufacturer="KODAK", model="DR 7500"))
    e = p.events[0]
    assert p.kind == "header" and e["event_uid"] == "1.2.3.300.1"
    assert e["dap"] == pytest.approx(0.05)  # 0.5 dGy·cm² -> Gy·cm²
    assert e["mas"] == 2.5 and e["exposure_time_s"] == 0.01
    assert e["sid_mm"] == 1800  # Kodak DR 7500 reports decimetres
    assert e["filter_cu_mm"] == 0.1 and e["filter_al_mm"] == 1.0
    assert e["ei_vendor_unit"] == "EI (mbels)" and e["exposure_index"] == 300


def test_text_report_ignored():
    assert parse(f.text_report()).kind == "ignored"


# ------------------------------------------------------------------------------ storing


def _events(session, uid):
    st = session.scalar(select(Study).filter_by(study_uid=uid))
    return st, list(session.scalars(select(Event).filter_by(study_id=st.id)))


def test_store_is_idempotent(session):
    store = Store(session, SECRET)
    ds = f.ct_rdsr()
    assert store.store(parse(ds)).status == "imported"
    assert store.store(parse(ds)).status == "duplicate"
    st, evs = _events(session, "1.2.3.100")
    assert len(evs) == 2 and st.total_dlp == pytest.approx(822.5)
    assert st.n_localizer == 1 and st.n_spiral == 1 and st.ctdivol_max == 45.0
    assert st.age_precision == "exact" and st.patient.pseudo_id.startswith("P-")


def test_cumulative_rdsr_adds_only_new_events(session):
    store = Store(session, SECRET)
    first = [("e1", "113805", "Constant Angle Acquisition", "Topogram", 0.1, 2.5)]
    both = first + [("e2", "P5-08001", "Spiral Acquisition", "Head", 45.0, 820.0)]
    store.store(parse(f.ct_rdsr(study_uid="1.2.3.110", sop_uid="1.2.3.110.1", events=first)))
    r = store.store(parse(f.ct_rdsr(study_uid="1.2.3.110", sop_uid="1.2.3.110.2",
                                    events=both)))
    assert r.events_added == 1
    st, evs = _events(session, "1.2.3.110")
    assert sorted(e.event_uid for e in evs) == ["e1", "e2"] and st.n_events == 2


def test_rdsr_supersedes_image_headers(session):
    store = Store(session, SECRET)
    uid = "1.2.3.200"
    store.store(parse(f.dx_image(study_uid=uid, sop_uid=uid + ".9")))
    store.store(parse(f.proj_rdsr(study_uid=uid, sop_uid=uid + ".1")))
    _, evs = _events(session, uid)
    assert sorted(e.event_uid for e in evs) == ["a1", "f1"]  # header event replaced
    r = store.store(parse(f.dx_image(study_uid=uid, sop_uid=uid + ".8")))
    assert r.status == "superseded"


def test_for_processing_copy_is_not_counted_twice(session):
    store = Store(session, SECRET)
    store.store(parse(f.dx_image(study_uid="1.2.3.310", sop_uid="1.2.3.310.1")))
    store.store(parse(f.dx_image(study_uid="1.2.3.310", sop_uid="1.2.3.310.2",
                                 sop_class=f.DX_PROC)))
    st, evs = _events(session, "1.2.3.310")
    assert len(evs) == 1 and st.total_dap == pytest.approx(0.05)
    assert store.stats["duplicate_exposures"] == 1


def test_links_to_existing_patient_and_device(session):
    legacy = Patient(legacy_sha256=hashlib.sha256(b"P1").hexdigest(), pseudo_id="P-LEGAC-Y0001")
    dev = Device(identity_key=device_key("ACME", "Model X", "DX1", "DXROOM"),
                 manufacturer="ACME", display_name="DR Room 1", is_local=True)
    session.add_all([legacy, dev])
    session.flush()
    store = Store(session, SECRET)
    r = store.store(parse(f.dx_image(study_uid="1.2.3.320", sop_uid="1.2.3.320.1")))
    st = session.get(Study, r.study_id)
    assert st.patient_id == legacy.id and legacy.patient_id == "P1"  # hash -> clear link
    assert st.device_id == dev.id
    # an unknown device is created as external until an admin decides
    r2 = store.store(parse(f.dx_image(study_uid="1.2.3.321", sop_uid="1.2.3.321.1",
                                      serial="NEW")))
    assert session.get(Study, r2.study_id).device.is_local is False


def test_ignored_objects_are_recorded_once(session):
    store = Store(session, SECRET)
    assert store.store(parse(f.text_report())).status == "ignored"
    assert store.store(parse(f.text_report())).status == "duplicate"
    n = session.scalar(select(func.count()).select_from(IngestedObject)
                       .where(IngestedObject.status == "ignored"))
    assert n == 1


def test_glued_vendor_dose_units():
    from dozimetrix.dicom.units import convert, normalise_unit

    # Siemens Ysio writes the DAP unit as 'Gym2' (UCUM: Gy.m2)
    assert normalise_unit("Gym2") == "gy.m2" and normalise_unit("mGycm") == "mgy.cm"
    assert convert(0.00000129, "Gym2", "Gy.cm2") == pytest.approx(0.0129)
    assert normalise_unit("mGy") == "mgy" and normalise_unit("Gy") == "gy"


def test_measurement_without_a_number():
    from pydicom.dataset import Dataset

    from dozimetrix.dicom.sr import tree

    item = Dataset()
    item.ValueType, item.RelationshipType = "NUM", "CONTAINS"
    cn = Dataset()
    cn.CodeValue, cn.CodingSchemeDesignator, cn.CodeMeaning = "113738", "DCM", "Dose (RP)"
    item.ConceptNameCodeSequence = [cn]
    mv = Dataset()  # no NumericValue: a Numeric Value Qualifier explains why
    u = Dataset()
    u.CodeValue, u.CodingSchemeDesignator, u.CodeMeaning = "Gy", "UCUM", "Gy"
    mv.MeasurementUnitsCodeSequence = [u]
    item.MeasuredValueSequence = [mv]
    root = Dataset()
    root.ValueType, root.ContentSequence = "CONTAINER", [item]
    root.ConceptNameCodeSequence = [cn]
    assert tree(root).num("113738", "Gy") is None


# ------------------------------------------------------------------- staff, NM / PET


def test_operator_from_the_dose_report_participants():
    p = parse(f.ct_rdsr(staff=[("TECH^ANA", "113851"), ("DOC^ION", "113850")]))
    assert p.study["operator_name"] == "TECH^ANA"
    assert p.study["performing_physician"] == "DOC^ION"
    assert parse(f.ct_rdsr()).study["operator_name"] is None


def test_ct_image_header_fills_the_staff_of_a_known_study(session):
    store = Store(session, SECRET)
    assert store.store(parse(f.ct_image(study_uid="9.9.1", sop_uid="9.9.1.1"))).status \
        == "ignored"  # a study we do not have
    store.store(parse(f.ct_rdsr()))
    r = store.store(parse(f.ct_image()))
    assert r.status == "imported"
    s = session.scalar(select(Study).filter_by(study_uid="1.2.3.100"))
    assert (s.operator_name, s.performing_physician) == ("RAD^ANA", "DOC^ION")
    assert s.n_events == 2  # no events from an image header
    # names already there are kept
    store.store(parse(f.ct_image(sop_uid="1.2.3.100.8", operator="OTHER^ONE")))
    assert s.operator_name == "RAD^ANA"
    assert parse(f.ct_image(operator=None, physician=None)).kind == "ignored"


def test_pet_header_administered_activity(session):
    p = parse(f.pet_image())
    assert p.kind == "nm_header" and p.study["modality"] == "PT"
    (ev,) = p.events
    assert ev["protocol"] == "Fluorodeoxyglucose" and ev["comment"] == "^18^Fluorine"
    assert ev["extra_json"]["activity_mbq"] == pytest.approx(185.0)
    store = Store(session, SECRET)
    store.store(p)
    store.store(parse(f.pet_image(sop_uid="1.2.3.500.2")))  # another image, same injection
    s = session.scalar(select(Study).filter_by(study_uid="1.2.3.500"))
    assert s.n_events == 1 and s.admin_activity_mbq == pytest.approx(185.0)


def test_nm_header_with_only_the_radionuclide():
    ds = f.pet_image(study_uid="1.2.3.600", sop_uid="1.2.3.600.1")
    rp = ds.RadiopharmaceuticalInformationSequence[0]
    del rp.Radiopharmaceutical, rp.RadionuclideTotalDose, rp.RadiopharmaceuticalStartDateTime
    (ev,) = parse(ds).events  # Mediso NM: Tc-99m, no agent, no activity
    assert ev["comment"] == "^18^Fluorine" and ev["extra_json"]["activity_mbq"] is None
    del rp.RadionuclideCodeSequence
    assert parse(ds).kind == "ignored"


def test_mammography_header_organ_dose_is_in_dgy():
    ds = f.dx_image(study_uid="1.2.3.700", sop_uid="1.2.3.700.1", sop_class=MG_PRES)
    ds.Modality = "MG"
    ds.OrganDose = "0.0123"  # dGy
    ds.BodyPartThickness = "52"
    (ev,) = parse(ds).events
    assert ev["agd"] == pytest.approx(1.23) and ev["compression_thickness_mm"] == 52


def test_mammogram_copies_are_not_counted_twice(session):
    store = Store(session, SECRET)
    for sop, cls in (("1.2.3.710.1", MG_PRES), ("1.2.3.710.2", "1.2.840.10008.5.1.4.1.1.1.2.1")):
        ds = f.dx_image(study_uid="1.2.3.710", sop_uid=sop, sop_class=cls)
        ds.Modality, ds.OrganDose, ds.ImageLaterality = "MG", "0.0125", "L"
        del ds.ImageAndFluoroscopyAreaDoseProduct
        store.store(parse(ds))
    s = session.scalar(select(Study).filter_by(study_uid="1.2.3.710"))
    assert s.n_events == 1 and s.agd_left == pytest.approx(1.25)


def test_mammography_laterality_as_a_target_region_modifier():
    ds = f.proj_rdsr(study_uid="1.2.3.720", sop_uid="1.2.3.720.1")
    ev = next(it for it in ds.ContentSequence
              if it.ConceptNameCodeSequence[0].CodeValue == "113706")
    ev.ContentSequence.append(f.item("CODE", ("123014", "Target Region"),
                                     ("76752008", "Breast", "SCT"), children=[
        f.item("CODE", ("272741003", "Laterality"), ("24028007", "Right", "SCT"),
               rel="HAS CONCEPT MOD")]))
    assert parse(ds).events[0]["laterality"] == "R"


def test_pet_ct_is_pt_whichever_part_comes_first(session):
    store = Store(session, SECRET)
    store.store(parse(f.ct_rdsr(study_uid="1.2.3.510", sop_uid="1.2.3.510.1")))
    store.store(parse(f.pet_image(study_uid="1.2.3.510", sop_uid="1.2.3.510.2")))
    s = session.scalar(select(Study).filter_by(study_uid="1.2.3.510"))
    assert s.modality == "PT" and s.total_dlp and s.admin_activity_mbq == pytest.approx(185.0)
    store.store(parse(f.pet_image(study_uid="1.2.3.511", sop_uid="1.2.3.511.1")))
    store.store(parse(f.ct_rdsr(study_uid="1.2.3.511", sop_uid="1.2.3.511.2")))
    t = session.scalar(select(Study).filter_by(study_uid="1.2.3.511"))
    assert t.modality == "PT" and t.total_dlp
    from dozimetrix.hybrid import label

    assert label(s.modality, s.total_dlp) == "PET/CT" and label("PT", None) == "PT"


def test_recompute_relabels_pet_ct_filed_as_ct(session):
    from dozimetrix.maintenance import relabel_hybrid

    store = Store(session, SECRET)
    store.store(parse(f.ct_rdsr(study_uid="1.2.3.520", sop_uid="1.2.3.520.1")))
    store.store(parse(f.pet_image(study_uid="1.2.3.520", sop_uid="1.2.3.520.2")))
    s = session.scalar(select(Study).filter_by(study_uid="1.2.3.520"))
    s.modality = "CT"  # as the code before this change stored it
    session.flush()
    assert relabel_hybrid(session) == 1
    session.expire_all()
    assert session.get(Study, s.id).modality == "PT"
    assert relabel_hybrid(session) == 0


def test_one_administration_in_two_studies_counts_once(session):
    """An early and a delayed PET sent as two studies: the injection counts on the first."""
    store = Store(session, SECRET)
    late = f.pet_image(study_uid="1.2.3.530", sop_uid="1.2.3.530.1", mbq=126.06)
    late.StudyTime = "120000"
    early = f.pet_image(study_uid="1.2.3.531", sop_uid="1.2.3.531.1", mbq=126.06)
    early.StudyTime = "102200"
    store.store(parse(late))  # the later study arrives first
    store.store(parse(early))
    a = session.scalar(select(Study).filter_by(study_uid="1.2.3.531"))
    b = session.scalar(select(Study).filter_by(study_uid="1.2.3.530"))
    assert a.admin_activity_mbq == pytest.approx(126.06)
    assert b.admin_activity_mbq is None
    (ev,) = b.events
    assert ev.extra_json["same_administration_as"] == a.id
    assert "same_administration_as" not in (a.events[0].extra_json or {})

    # another injection (stress after rest): its own administration
    other = f.pet_image(study_uid="1.2.3.532", sop_uid="1.2.3.532.1", mbq=400.0)
    store.store(parse(other))
    c = session.scalar(select(Study).filter_by(study_uid="1.2.3.532"))
    assert c.admin_activity_mbq == pytest.approx(400.0)

    from dozimetrix.maintenance import settle_administrations
    from dozimetrix.net.qr import needs_activity

    assert settle_administrations(session) == 0  # stable
    assert not needs_activity(session, "1.2.3.530")  # not fetched again


def test_lookup_tables_are_built_once_per_store(session, monkeypatch):
    """Classifier / Matcher / Evaluator load whole tables: not once per object."""
    from dozimetrix import alerts, classify, indications

    built = {"c": 0, "m": 0, "e": 0}
    for mod, name, key in ((classify, "Classifier", "c"), (indications, "Matcher", "m"),
                           (alerts, "Evaluator", "e")):
        orig = getattr(mod, name)

        def make(*a, _o=orig, _k=key, **kw):
            built[_k] += 1
            return _o(*a, **kw)
        monkeypatch.setattr(mod, name, make)
    store = Store(session, SECRET)
    for i in range(3):
        r = store.store(parse(f.ct_rdsr(study_uid=f"1.2.3.9{i}", sop_uid=f"1.2.3.9{i}.1")))
        assert r.status == "imported"
    assert built["c"] == 1 and built["e"] == 1 and built["m"] <= 1


# ------------------------------------------------------------ CT without a dose report


def test_ct_series_header_gives_an_estimated_event():
    p = parse(f.ct_series_image(ctdivol=10.0, count=50, spacing=5.0))
    assert p.kind == "ct_header" and p.study["modality"] == "CT"
    (e,) = p.events
    assert e["event_uid"] == "1.2.3.600.9" and e["event_type"] == "spiral"
    assert e["ctdivol"] == 10.0 and e["scan_length_mm"] == 250.0
    assert e["dlp"] == pytest.approx(250.0)  # 10 mGy x 25 cm
    assert e["extra_json"]["dlp_estimated"] and e["kvp"] == 120 and e["exposure_time_s"] == 0.5
    # without the image count (C-MOVE): the CTDIvol only, no DLP
    e2 = parse(f.ct_series_image(count=None)).events[0]
    assert e2["ctdivol"] == 10.0 and e2["dlp"] is None
    assert parse(f.ct_series_image(image_type=("DERIVED", "SECONDARY"))).kind == "ignored"
    loc = parse(f.ct_series_image(image_type=("ORIGINAL", "PRIMARY", "LOCALIZER"))).events[0]
    assert loc["is_localizer"] and loc["event_type"] == "localizer"


def test_ct_headers_import_then_the_dose_report_replaces_them(session):
    store = Store(session, SECRET)
    assert store.store(parse(f.ct_series_image(sop_uid="1.2.3.600.1"))).status == "imported"
    store.store(parse(f.ct_series_image(sop_uid="1.2.3.600.2", series_uid="1.2.3.600.8",
                                        ctdivol=4.0, count=20, spacing=3.0)))
    st = session.scalar(select(Study).filter_by(study_uid="1.2.3.600"))
    assert st.source_kind == "ct_header" and st.n_events == 2 and st.modality == "CT"
    assert st.total_dlp == pytest.approx(250.0 + 24.0)
    # the dose report arrives later: it replaces the estimated header events
    store.store(parse(f.ct_rdsr(study_uid="1.2.3.600", sop_uid="1.2.3.600.50")))
    session.refresh(st)
    assert st.source_kind == "ct_rdsr" and st.n_events == 2
    assert st.total_dlp == pytest.approx(822.5)
    # and a header arriving after the report is superseded
    assert store.store(parse(f.ct_series_image(sop_uid="1.2.3.600.3", series_uid="1.2.3.600.7"))
                       ).status == "superseded"


# ------------------------------------------------------ a failed derive step is not silent


def test_failed_derive_is_marked_retried_and_given_up_visibly(session, monkeypatch):
    from dozimetrix import maintenance
    from dozimetrix.db.models import IngestedObject
    from dozimetrix.ingest import store as store_mod

    boom = {"on": True}
    real = store_mod.derive

    def flaky(*a, **k):
        if boom["on"]:
            raise RuntimeError("derive broke")
        return real(*a, **k)

    monkeypatch.setattr(store_mod, "derive", flaky)
    store = Store(session, SECRET)
    r = store.store(parse(f.ct_rdsr(study_uid="7.7", sop_uid="7.7.1")))
    assert r.status == "imported" and store.stats["classify_failed"] == 1
    obj = session.scalar(select(IngestedObject).filter_by(sop_instance_uid="7.7.1"))
    assert "derive failed (try 0)" in obj.message
    assert maintenance.derive_status(session) == {"derive_pending": 1, "derive_gave_up": 0}
    # still failing: the try count rises, then it is given up on, visibly
    for n in range(1, 5):
        out = maintenance.repair_failed_derive(session, tries=5)
        assert out["failed"] == 1 and f"(try {n})" in obj.message
    out = maintenance.repair_failed_derive(session, tries=5)
    assert out["gave_up"] == 1 and "gave up" in obj.message
    assert maintenance.derive_status(session) == {"derive_pending": 0, "derive_gave_up": 1}
    assert maintenance.repair_failed_derive(session)["retried"] == 0  # not retried again


def test_failed_derive_is_repaired_once_the_fault_is_gone(session, monkeypatch):
    from dozimetrix import maintenance
    from dozimetrix.db.models import IngestedObject
    from dozimetrix.ingest import store as store_mod

    real, state = store_mod.derive, {"fail": True}

    def flaky(*a, **k):
        if state["fail"]:
            raise RuntimeError("derive broke")
        return real(*a, **k)

    monkeypatch.setattr(store_mod, "derive", flaky)
    store = Store(session, SECRET)
    store.store(parse(f.ct_rdsr(study_uid="7.8", sop_uid="7.8.1")))
    state["fail"] = False
    assert maintenance.repair_failed_derive(session)["repaired"] == 1
    obj = session.scalar(select(IngestedObject).filter_by(sop_instance_uid="7.8.1"))
    assert "derive failed" not in obj.message and "derived on retry" in obj.message
    assert maintenance.derive_status(session) == {"derive_pending": 0, "derive_gave_up": 0}


# ------------------------------------------------------------ vendors that differ from the standard


def test_ct_header_records_the_contrast_agent():
    ds = f.ct_series_image()
    assert parse(ds).events[0]["extra_json"]["contrast"] is None  # nothing said: not "native"
    ds.ContrastBolusAgent = "IOMERON 350"
    ds.ContrastBolusRoute = "IV"
    ds.ContrastBolusVolume = 80
    c = parse(ds).events[0]["extra_json"]["contrast"]
    assert c == {"agent": "IOMERON 350", "route": "IV", "volume_ml": 80.0}
    ds.ContrastBolusAgent, ds.ContrastBolusVolume = "NONE", None
    del ds.ContrastBolusVolume
    assert parse(ds).events[0]["extra_json"]["contrast"] is None


def test_ct_header_phantom_comes_from_the_code_sequence():
    iec = parse(f.ct_series_image(phantom=("113691", "IEC Body Dosimetry Phantom"))).events[0]
    assert iec["ct_phantom_cm"] == 32
    head = parse(f.ct_series_image(phantom=("113690", "IEC Head Dosimetry Phantom"))).events[0]
    assert head["ct_phantom_cm"] == 16
    # a vendor's own coding scheme: the meaning names the size
    own = parse(f.ct_series_image(phantom=("L-007N32", "Vendor PMMA CT dosimetry Phantom, 32 cm",
                                           "VendorScheme"))).events[0]
    assert own["ct_phantom_cm"] == 32
    # nothing said (or nothing recognisable): unknown, never guessed
    assert parse(f.ct_series_image()).events[0]["ct_phantom_cm"] is None
    assert parse(f.ct_series_image(phantom=("X1", "Some phantom", "V"))).events[0][
        "ct_phantom_cm"] is None


def test_ct_rdsr_phantom_with_a_vendor_code():
    own = ("L-007N16", "Vendor PMMA CT dosimetry Phantom, 16 cm", "VendorScheme")
    ev = parse(f.ct_rdsr(phantom=own)).events
    assert {e["ct_phantom_cm"] for e in ev} == {16}
    assert {e["ct_phantom_cm"] for e in parse(f.ct_rdsr()).events} == {16}  # the DICOM code


def test_ct_header_scan_type_without_acquisition_type():
    def kind(**kw):
        return parse(f.ct_series_image(acquisition=None, pitch=None, **kw)).events[0]["event_type"]

    assert kind(scan_options="HELIX") == "spiral"                      # Philips
    assert kind(scan_options=["HELICAL_CT", "SAB"]) == "spiral"        # a list of options
    assert kind(scan_options="HELICAL_CT") == "spiral"                 # Toshiba
    assert kind(scan_options="AXIAL") == "axial"
    assert kind(scan_options="SCOUT") == "localizer"
    assert kind(scan_options="SURVIEW") == "localizer"
    assert kind(image_type=("ORIGINAL", "PRIMARY", "AXIAL", "CT_SOM5 SPI")) == "spiral"   # Siemens
    assert kind(image_type=("ORIGINAL", "PRIMARY", "AXIAL", "CT_SOM5 SEQ")) == "axial"
    assert kind(image_type=("ORIGINAL", "PRIMARY", "AXIAL", "CT_SOM5 TOP")) == "localizer"
    # the Image Type's "AXIAL" is the image plane: it says nothing about the scan mode
    assert kind(image_type=("ORIGINAL", "PRIMARY", "AXIAL")) is None
    assert kind(scan_options="PERFUSION") is None
    # the standard attributes still win
    assert parse(f.ct_series_image(acquisition="SEQUENCED", pitch=None)).events[0][
        "event_type"] == "axial"
    assert parse(f.ct_series_image(acquisition=None)).events[0]["event_type"] == "spiral"  # pitch


def test_ct_header_dlp_uses_the_z_range_not_count_times_thickness():
    """Aquilion PRIME cardiac CTA: 696 images 0.3 mm apart, 0.5 mm thick, 40 mm beam. The
    console's own DLP for the acquisition is 199.0 mGy.cm (8.4 mGy over 237 mm)."""
    from dozimetrix.ingest.parse import mark_series_instances, mark_series_last_z
    ds = f.ct_series_image(ctdivol=8.4, count=None, spacing=0.5)
    ds.TotalCollimationWidth = 40.0
    ds.ImagePositionPatient = [0, 0, -917.5]
    mark_series_instances(ds, 696)
    mark_series_last_z(ds, -1126.0)
    e = parse(ds).events[0]
    assert e["scan_length_mm"] == pytest.approx(208.5 + 0.5 + 28.0)
    assert e["dlp"] == pytest.approx(199.1, abs=0.2)
    assert e["extra_json"]["dlp_method"] == "z_extent" and e["extra_json"]["overrange_mm"] == 28.0
    # an axial series gets no over-ranging; without the last z the old estimate remains
    ax = f.ct_series_image(ctdivol=8.4, count=None, spacing=0.5, acquisition="SEQUENCED", pitch=None)
    ax.ImagePositionPatient = [0, 0, 0.0]
    mark_series_last_z(ax, -100.0)
    assert parse(ax).events[0]["scan_length_mm"] == pytest.approx(100.5)
    old = f.ct_series_image(ctdivol=8.4, count=696, spacing=0.5)
    assert parse(old).events[0]["extra_json"]["dlp_method"] == "count_x_thickness"


def test_legacy_ge_ct_without_ctdivol_is_kept_as_technique_only():
    """A decommissioned single-row GE scanner: dynamic (sequential) mode, no CTDIvol in the header."""
    ds = f.ct_series_image(ctdivol=None, count=None, spacing=5.0, acquisition=None,
                           scan_options="DYNAMIC MODE", pitch=None)
    ds.Manufacturer = "GE MEDICAL SYSTEMS"
    ds.KVP, ds.XRayTubeCurrent, ds.ExposureTime = 120, 100, 2000
    del ds.CTDIvol
    p = parse(ds)
    assert p.kind == "ct_header"
    (e,) = p.events
    assert e["event_type"] == "axial" and e["kvp"] == 120 and e["ma"] == 100
    assert e["mas"] == pytest.approx(200.0) and e["extra_json"]["mas_per_image"] == 200.0
    from dozimetrix.ingest.parse import mark_series_instances
    mark_series_instances(ds, 17)  # 17 images = 17 rotations of 100 mA x 2 s
    assert parse(ds).events[0]["mas"] == pytest.approx(3400.0)
    assert e["extra_json"]["dose_missing"] and "ctdivol" not in e and "dlp" not in e  # no image count
    loc = f.ct_series_image(ctdivol=None, count=None, acquisition=None, scan_options="LOCALIZER MODE",
                            pitch=None, image_type=("ORIGINAL", "PRIMARY", "LOCALIZER"))
    loc.Manufacturer = "GE MEDICAL SYSTEMS"
    del loc.CTDIvol
    assert parse(loc).events[0]["is_localizer"]
    # no CTDIvol on another vendor, or without the MODE option: still no dose information
    other = f.ct_series_image(ctdivol=None, count=None, scan_options="DYNAMIC MODE", pitch=None)
    del other.CTDIvol
    other.Manufacturer = "SIEMENS"
    assert parse(other).kind != "ct_header"


def test_placeholder_birth_dates_are_not_birth_dates():
    import datetime as dt

    from dozimetrix.ingest.parse import _birth_date
    for v in ("17530101", "19000101", "00000000", "", None, "18580101"):
        assert _birth_date(v) is None
    assert _birth_date("20100315") == dt.date(2010, 3, 15)
    # the header then falls back to the DICOM Patient Age
    ds = f.ct_series_image()
    ds.PatientBirthDate, ds.PatientAge = "17530101", "011M"
    p = parse(ds)
    assert p.patient["birth_date"] is None and p.study["dicom_age"] == "011M"


def test_console_counter_ids_of_the_old_ge_scanner_do_not_collide():
    ds = f.ct_series_image()
    ds.InstitutionName, ds.PatientID = "CTSynergy", "111"
    assert parse(ds).patient["patient_id"] == "CTSynergy-111"
    ds.PatientID = "2990101999999"  # a real ID is left alone
    assert parse(ds).patient["patient_id"] == "2990101999999"
    ds.InstitutionName, ds.PatientID = "SOME HOSPITAL", "111"
    assert parse(ds).patient["patient_id"] == "111"


def test_legacy_ge_dose_is_estimated_from_the_published_nctdiw():
    """17 sequential 3 mm images 5 mm apart, 80 mA x 2 s = 160 mAs, 120 kV: CTDIw = 5.2 x 1.6
    = 8.32 mGy, CTDIvol = CTDIw x 3/5, DLP = CTDIw x 17 x 3 mm = 42.4 mGy.cm (any increment)."""
    from dozimetrix.ingest.parse import mark_series_instances, mark_series_last_z
    ds = f.ct_series_image(ctdivol=None, count=None, spacing=3.0, acquisition=None,
                           scan_options="DYNAMIC MODE", pitch=None)
    ds.Manufacturer = "GE MEDICAL SYSTEMS"
    ds.KVP, ds.XRayTubeCurrent, ds.ExposureTime = 120, 80, 2000
    del ds.CTDIvol
    ds.ImagePositionPatient = [0, 0, 12.0]
    mark_series_instances(ds, 17)
    mark_series_last_z(ds, 12.0 - 16 * 5.0)
    e = parse(ds).events[0]
    assert e["ctdivol"] == pytest.approx(8.32 * 3 / 5) and e["scan_length_mm"] == pytest.approx(85.0)
    assert e["dlp"] == pytest.approx(42.43, abs=0.02) and e["ct_phantom_cm"] == 32
    x = e["extra_json"]
    assert x["dose_estimated"] and x["dlp_method"] == "legacy_ge_nctdiw" and not x["dose_missing"]
    # the DLP does not depend on the table increment: contiguous slices give the same value
    mark_series_last_z(ds, 12.0 - 16 * 3.0)
    assert parse(ds).events[0]["dlp"] == pytest.approx(e["dlp"])
    # a voltage with no calibration, or a scout, gets no dose
    ds.KVP = 110
    assert "dlp" not in parse(ds).events[0]


# ------------------------------------- reconstructions of one CT scan count once


def _recon_image(series, sop, kernel, thick, z0, z1, ctdi0, ctdi1, t0, t1, acq=2, ieu=None):
    from dozimetrix.ingest.parse import mark_series_last

    ds = f.ct_series_image(study_uid="1.2.3.900", sop_uid=sop, series_uid=series,
                           ctdivol=ctdi0, count=None, spacing=thick, pitch=0.55)
    ds.KVP = 130
    ds.TotalCollimationWidth = 19.2
    ds.DataCollectionDiameter = 500.084
    ds.ConvolutionKernel = kernel
    ds.FrameOfReferenceUID = "1.2.3.900.77"
    ds.AcquisitionNumber = acq
    ds.AcquisitionDate = "20260105"
    ds.AcquisitionTime = t0
    ds.ImagePositionPatient = [0, 0, z0]
    if ieu:
        ds.IrradiationEventUID = ieu
    mark_series_last(ds, z1, ctdi1, t1)
    return ds


def test_reconstructions_of_one_ct_scan_are_one_event(session):
    store = Store(session, SECRET)
    for i, (series, kernel, thick, z0) in enumerate([("1.2.3.900.2", "H32s", 5.0, -597.0),
                                                     ("1.2.3.900.3", "H31s", 3.0, -601.6),
                                                     ("1.2.3.900.4", "H90s", 1.5, -601.6)]):
        z1 = -327.0 if thick == 5.0 else -319.6
        r = store.store(parse(_recon_image(series, f"{series}.1", kernel, thick, z0, z1,
                                           101.99, 14.57, "194604.23", "194643.27")))
        assert r.status == "imported" and r.events_added == (1 if i == 0 else 0)
    st, evs = _events(session, "1.2.3.900")
    assert st.n_events == 1 and len(evs) == 1
    assert len(evs[0].extra_json["reconstructions"]) == 3
    assert st.total_dlp == pytest.approx(58.28 * 29.84, rel=0.01)  # report: 1480; was ~3x
    assert store.stats["reconstructions_merged"] == 2


def test_another_acquisition_of_the_same_range_is_another_event(session):
    store = Store(session, SECRET)
    store.store(parse(_recon_image("1.2.3.900.2", "1.2.3.900.2.1", "H31s", 3.0, -600.0,
                                   -320.0, 60.0, 20.0, "100000", "100030")))
    store.store(parse(_recon_image("1.2.3.900.5", "1.2.3.900.5.1", "H31s", 3.0, -600.0,
                                   -320.0, 60.0, 20.0, "100200", "100230", acq=3)))
    st, evs = _events(session, "1.2.3.900")
    assert st.n_events == 2


def test_ct_header_irradiation_event_uid_and_mean_ctdivol():
    ds = _recon_image("1.2.3.900.2", "1.2.3.900.2.1", "H31s", 3.0, -601.6, -319.6, 101.99,
                      14.57, "194604.23", "194643.27", ieu=["1.2.3.900.88", "1.2.3.900.89"])
    (ev,) = parse(ds).events
    assert ev["extra_json"]["irradiation_event_uids"] == ["1.2.3.900.88", "1.2.3.900.89"]
    assert ev["ctdivol"] == pytest.approx((101.99 + 14.57) / 2)
    assert ev["extra_json"]["acquisition_time_range"] == ["2026-01-05T19:46:04.230000",
                                                          "2026-01-05T19:46:43.270000"]


def test_ct_header_ctdivol_is_the_mean_of_the_images_read_along_the_series():
    from dozimetrix.ingest.parse import mark_series_last

    ds = f.ct_series_image(ctdivol=94.0, count=None, spacing=5.0)
    ds.ImagePositionPatient = [0, 0, -597.0]
    mark_series_last(ds, -327.0, 15.0, None, samples=[{"ctdivol": 30.0}, {"ctdivol": 53.0},
                                                      {"ctdivol": None}, {"ctdivol": 15.0}])
    (ev,) = parse(ds).events
    assert ev["ctdivol"] == pytest.approx((94 + 30 + 53 + 15) / 4)
    assert ev["extra_json"]["reconstructions"][0]["ctdivol"] == [94.0, 30.0, 53.0, 15.0]


def test_legacy_ge_reconstructions_of_one_axial_scan_are_one_event(session):
    """A GE Revolution CT writes no CTDIvol: the legacy estimate. Its 5, 2.5 and 1.25 mm
    reconstructions of one axial scan share the Irradiation Event UID: one event."""
    from dozimetrix.ingest.parse import mark_series_instances, mark_series_last

    store = Store(session, SECRET)
    for series, thick, n, kernel in [("1.2.3.950.2", 5.0, 32, "STANDARD"),
                                     ("1.2.3.950.301", 2.5, 64, "STANDARD"),
                                     ("1.2.3.950.302", 1.25, 128, "BONEPLUS")]:
        ds = f.ct_series_image(study_uid="1.2.3.950", sop_uid=series + ".1", series_uid=series,
                               ctdivol=None, count=None, spacing=thick, acquisition=None,
                               scan_options="AXIAL MODE", pitch=None)
        del ds.CTDIvol
        ds.Manufacturer = "GE MEDICAL SYSTEMS"
        ds.KVP, ds.XRayTubeCurrent, ds.ExposureTime = 120, 349, 1000
        ds.ConvolutionKernel = kernel
        ds.IrradiationEventUID = "1.2.3.950.77"
        ds.FrameOfReferenceUID = "1.2.3.950.88"
        ds.AcquisitionNumber, ds.AcquisitionDate, ds.AcquisitionTime = 1, "20260105", "213525"
        ds.ImagePositionPatient = [0, 0, 160.0 - thick / 2]
        mark_series_instances(ds, n)
        mark_series_last(ds, 0.0 + thick / 2, None, "213534")
        store.store(parse(ds))
    st, evs = _events(session, "1.2.3.950")
    assert len(evs) == 1 and len(evs[0].extra_json["reconstructions"]) == 3
    # CTDIw = 5.2 x 3.49 = 18.15 mGy over 160 mm (the 5 mm series alone: 32 x 5 mm)
    assert st.total_dlp == pytest.approx(18.148 * 16.0, rel=0.01)


def test_header_estimate_of_a_calibrated_model_is_scaled_to_its_dose_report():
    from dozimetrix.ingest.parse import HEADER_CALIBRATION

    ds = _recon_image("1.2.3.900.2", "1.2.3.900.2.1", "H31s", 3.0, -600.0, -320.0, 50.0, 50.0,
                      "100000", "100030")
    ds.ManufacturerModelName = "Somatom X"
    plain = parse(ds).events[0]
    ds.ManufacturerModelName = "Emotion 16"
    (ev,) = parse(ds).events
    c = HEADER_CALIBRATION["emotion 16"]
    assert ev["ctdivol"] == pytest.approx(plain["ctdivol"] * c["ctdivol"])
    assert ev["scan_length_mm"] == pytest.approx(plain["scan_length_mm"] * c["length"])
    assert ev["extra_json"]["calibration"]["model"] == "Emotion 16"
    assert plain["extra_json"]["calibration"] is None


@pytest.mark.parametrize("iop, tilt, reformat", [
    ([1, 0, 0, 0, 1, 0], None, False),                                  # axial
    ([0.99, 0.05, 0.13, -0.07, 0.97, 0.22], 0, True),                    # oblique "AXIAL"
    ([0.99, 0.05, 0.13, 0.11, 0.22, -0.97], 0, True),                    # coronal
    ([1, 0, 0, 0, 0.9659, 0.2588], 15, False),                          # gantry tilted 15
    ([1, 0, 0, 0, 0.9998, 0.0175], 0, False),                           # 1 degree: slack
])
def test_reformats_labelled_axial_give_no_dose(iop, tilt, reformat):
    ds = f.ct_series_image(count=None)
    ds.ImageOrientationPatient = iop
    if tilt is not None:
        ds.GantryDetectorTilt = tilt
    assert (parse(ds).kind != "ct_header") is reformat


# --- importing files from disk ------------------------------------------------------------

def _write(ds, path, preamble=True):
    from pydicom.dataset import FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian

    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.save_as(path, enforce_file_format=True)
    if not preamble:  # some archives strip the 128-byte preamble and the DICM prefix
        path.write_bytes(path.read_bytes()[132:])


def test_import_paths_reads_odd_files_and_skips_bad_ones(session, tmp_path):
    from dozimetrix.ingest.files import import_paths

    (tmp_path / "a" / "b").mkdir(parents=True)
    _write(f.dx_image(study_uid="5.1", sop_uid="5.1.1"), tmp_path / "a" / "ok.dcm")
    _write(f.dx_image(study_uid="5.2", sop_uid="5.2.1"), tmp_path / "a" / "b" / "bare",
           preamble=False)
    (tmp_path / "a" / "notes.txt").write_text("not a DICOM file")
    _write(f.dx_image(study_uid="5.4", sop_uid="5.4.1"), tmp_path / "a" / "cut.dcm")
    raw = (tmp_path / "a" / "cut.dcm").read_bytes()
    (tmp_path / "a" / "cut.dcm").write_bytes(raw[:len(raw) // 2])
    nouid = f.dx_image(study_uid="5.3", sop_uid="5.3.1")
    _write(nouid, tmp_path / "a" / "nouid.dcm")
    import pydicom

    d = pydicom.dcmread(tmp_path / "a" / "nouid.dcm")
    del d.SOPInstanceUID
    d.save_as(tmp_path / "a" / "nouid.dcm")
    seen = []
    store = import_paths(session, [tmp_path / "a", tmp_path / "missing"], b"s" * 32, batch=1,
                         progress=lambda i, p, r: seen.append((p.name, r.status)))
    statuses = dict(seen)
    assert set(statuses) == {"ok.dcm", "bare", "cut.dcm", "notes.txt", "nouid.dcm"}
    assert statuses["notes.txt"] == statuses["nouid.dcm"] == "not_dicom"
    assert statuses["cut.dcm"] == "failed" and store.stats["not_dicom"] == 2
    assert statuses["ok.dcm"] == statuses["bare"] != "failed"
    assert store.stats["failed"] == 1
    assert {s for s in session.scalars(select(Study.study_uid))} >= {"5.1", "5.2"}


def test_files_in_a_directory_are_read_in_order(tmp_path):
    from dozimetrix.ingest.files import iter_files

    for n in ("b", "a", "c/d"):
        (tmp_path / n).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / n).write_text("")
    assert [p.relative_to(tmp_path).as_posix() for p in iter_files([tmp_path])] == \
        ["a", "b", "c/d"]
    assert list(iter_files([tmp_path / "nope"])) == []
