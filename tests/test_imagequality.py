"""Image quality of DX/CR images: the measurements on synthetic phantoms of known noise, blur,
halo and clipping; the exposure indicators; the scoring; the cache; the import hook that keeps
the image; the scorer run from the cache; the API."""

import datetime as dt
import os
import time

import pytest
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian
from sqlalchemy import select

from dozimetrix.imagequality import cache as iqcache
from dozimetrix.imagequality import eligible, score
from dozimetrix.imagequality.indicator import action, indicator
from tests import dicom_factory as f

np = pytest.importorskip("numpy")
from dozimetrix.imagequality import metrics, png  # noqa: E402

SECRET = b"t" * 32
DX = "1.2.840.10008.5.1.4.1.1.1.1"
SPACING = 0.2
W, C = 2000, 2000  # window: display = (raw - 1000) / 2000


def phantom(*, noise=20.0, blur=1.0, halo=0.0, background=True, mono1=False, clip=False,
            size=512, study_uid="1.2.3.700", sop="1.2.3.700.1", seed=1, field=None,
            marker=False, chest=False, strip=False, slots=False, cut=False, padded=False):
    """A soft-tissue block (display 0.5) with a bone rectangle (0.75) on a dark, flat background
    (0.02), Gaussian noise of ``noise`` raw units (display noise = noise / 2000), edges blurred by
    a Gaussian of ``blur`` pixels, optionally over-sharpened (unsharp mask of gain ``halo``).
    ``marker``: a burned-in white letter-sized block in the soft tissue. ``chest``: instead, the
    trunk with air beside it, two dark lungs (0.06-0.29) down to row 300 and a bright abdomen below.
    ``strip``: a thin bright line along the right edge (a detector edge); ``slots``: narrow black
    gaps cut into the anatomy from its top (air between fingers); ``cut``: the anatomy runs out of
    the field at the bottom and the right. ``padded``: a rotated image's corners, a constant grey."""
    rng = np.random.default_rng(seed)
    img = np.full((size, size), 1000 + 0.02 * W if background else 1000 + 0.5 * W, np.float64)
    a0, a1 = (size // 8, size - size // 8) if background else (0, size)
    img[a0:a1, a0:a1] = 1000 + 0.5 * W
    b0, b1 = size // 3, size - size // 3
    img[b0:b1, b0 + 20:b1 - 20] = 1000 + 0.75 * W
    if cut:
        img[a0:, a0:] = 1000 + 0.5 * W
        img[b0:, b0 + 20:] = 1000 + 0.75 * W
    if slots:
        for x in range(a0 + 60, a1 - 60, 40):
            img[a0:a0 + 120, x:x + 8] = 900  # below the window: display black
    if strip:
        img[:, -6:] = 1000 + 0.6 * W
    if marker:
        img[a0 + 40:a0 + 70, a0 + 40:a0 + 62] = 1000 + 1.2 * W  # beyond the window: display white
    if chest:
        img[:, :] = 1000 + 0.5 * W
        ramp = 1000 + np.linspace(0.06, 0.29, 170)[None, :] * W  # not flat: lungs are not background
        img[60:300, 60:230] = ramp
        img[60:300, 282:452] = ramp[:, ::-1]
        img[300:, :] = 1000 + 0.75 * W
        img[:, :20] = img[:, -20:] = 1000 + 0.02 * W  # air beside the trunk: the real background
    if blur > 0:
        img = _gauss(img, blur)
    if halo > 0:
        img = img + halo * (img - _gauss(img, 3.0))
    img = img + rng.normal(0, noise, img.shape)
    if padded:  # after the noise: padding is exactly constant
        yy, xx = np.mgrid[:size, :size]
        img[(yy + xx < 100) | (yy + xx > 2 * size - 100)] = 1000 + 0.3 * W
    if clip:
        img[a0 + 10:a0 + 60, a0 + 10:a1 - 10] = 16383
    img = np.clip(img, 0, 16383)
    if mono1:
        img = 16383 - img
    ds = f.header(Dataset(), study_uid=study_uid, sop_uid=sop, modality="DX")
    ds.SOPClassUID = DX
    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta.MediaStorageSOPClassUID = DX
    ds.file_meta.MediaStorageSOPInstanceUID = sop
    ds.ImageType = ["ORIGINAL", "PRIMARY"]
    ds.PresentationIntentType = "FOR PRESENTATION"
    ds.Rows = ds.Columns = size
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 14, 13, 0
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME1" if mono1 else "MONOCHROME2"
    ds.WindowCenter = (16383 - C) if mono1 else C
    ds.WindowWidth = W
    ds.ImagerPixelSpacing = [SPACING, SPACING]
    ds.KVP, ds.Exposure, ds.ExposureTime = "60", "4", "20"
    ds.AcquisitionDate, ds.AcquisitionTime = "20251106", "101500"
    ds.BodyPartExamined, ds.ViewPosition = "KNEE", "AP"
    ds.PixelData = img.astype(np.uint16).tobytes()
    return ds


def _gauss(img, s):
    r = int(3 * s + 1)
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / s) ** 2)
    k /= k.sum()
    out = np.apply_along_axis(lambda v: np.convolve(np.pad(v, r, mode="edge"), k, "valid"), 0, img)
    return np.apply_along_axis(lambda v: np.convolve(np.pad(v, r, mode="edge"), k, "valid"), 1, out)


# ---------------------------------------------------------------------------- measurements


def test_noise_is_measured_in_display_units_and_scales():
    a = metrics.measure(phantom(noise=20))
    b = metrics.measure(phantom(noise=40))
    assert a["background"] is True
    assert a["noise"] == pytest.approx(20 / W, rel=0.25)
    assert b["noise"] / a["noise"] == pytest.approx(2.0, rel=0.15)


def test_edge_width_follows_the_blur_in_mm():
    sharp = metrics.measure(phantom(blur=1.0, noise=5))
    soft = metrics.measure(phantom(blur=3.0, noise=5))
    # 10-90 % of a Gaussian-blurred step: 2.56 sigma
    assert soft["edge_mm"] == pytest.approx(2.56 * 3.0 * SPACING, rel=0.3)
    assert soft["edge_mm"] > 1.8 * sharp["edge_mm"]


def test_edge_enhancement_shows_as_halo():
    plain = metrics.measure(phantom(halo=0.0, noise=5))
    enhanced = metrics.measure(phantom(halo=1.5, noise=5))
    assert enhanced["halo"] > plain["halo"] + 0.1


def test_monochrome1_is_turned_and_measured_alike():
    m2 = metrics.measure(phantom())
    m1 = metrics.measure(phantom(mono1=True))
    assert m1["background"] is True
    assert m1["noise"] == pytest.approx(m2["noise"], rel=0.15)
    assert m1["anatomy_frac"] == pytest.approx(m2["anatomy_frac"], abs=0.05)


def test_framing_counts_the_empty_field():
    m = metrics.measure(phantom())
    # anatomy 384 px of 512 per side; with the 1 cm margin (50 px) 484 px: 1 - (484/512)^2 = 0.11
    assert 0.05 < m["unused_frac"] < 0.15
    full = metrics.measure(phantom(background=False))
    assert full["background"] is False and full["unused_frac"] == 0


def test_preview_tiles_are_spread_over_the_image(monkeypatch):
    monkeypatch.setattr(metrics, "MAX_TILES", 6)
    m = metrics.measure(phantom(noise=5))
    assert m["noise_tiles_n"] > 6 and len(m["noise_tiles"]) <= 6
    rows = [y for y, _ in m["noise_tiles"]]
    assert max(rows) - min(rows) >= 128  # not only the first rows of tiles


def test_edges_keep_off_the_outline_and_the_markers():
    m = metrics.measure(phantom(noise=5, marker=True))
    a0, a1 = 512 // 8, 512 - 512 // 8
    # a profile is 12 px long, plus 2 mm (10 px at 0.2 mm): nothing within 22 px of the outline
    assert m["edge_n"] and all(min(y - a0, a1 - y, x - a0, a1 - x) >= 22 for y, x in m["edge_points"])
    near_marker = [(y, x) for y, x in m["edge_points"] if a0 + 20 <= y <= a0 + 90 and a0 + 20 <= x <= a0 + 82]
    assert not near_marker


def test_chest_lung_noise_and_field_below_the_lungs():
    m = metrics.measure(phantom(noise=20, background=False, chest=True), chest=True)
    assert m["chest"] is True
    assert m["noise_lung"] == pytest.approx(20 / W, rel=0.3)
    assert m["below_lungs_mm"] == pytest.approx((512 - 300) * SPACING, abs=3)
    plain = metrics.measure(phantom(noise=20, background=False, chest=True))
    assert plain["noise_lung"] is None and plain["below_lungs_mm"] is None


def test_a_long_chest_field_suggests_collimating_at_the_bottom():
    vals = {"noise": 0.0115, "edge_mm": 0.5, "cnr": 20, "halo": 0.1, "unused_frac": 0.1}
    long_ = score.score(vals, {"di": 0.0, "below_lungs_mm": 70.0}, _hist())
    assert [x["code"] for x in long_["suggestions"]] == ["collimate_bottom"]
    assert "7.0 cm" in long_["suggestions"][0]["text"]
    assert not score.score(vals, {"di": 0.0, "below_lungs_mm": 30.0}, _hist())["suggestions"]


def test_chest_exams_are_known_by_dozimetrix_exam_codes(session):
    from types import SimpleNamespace

    from dozimetrix.db.models import Code, CodeSystem
    from dozimetrix.imagequality.runner import _is_chest

    def code(system, value):
        cs = session.scalar(select(CodeSystem).where(CodeSystem.key == system))
        if cs is None:
            cs = CodeSystem(key=system, name=system)
            session.add(cs)
            session.flush()
        c = session.scalar(select(Code).where(Code.system_id == cs.id, Code.code == value))
        if c is None:
            c = Code(system_id=cs.id, code=value, meaning=value)
            session.add(c)
            session.flush()
        return SimpleNamespace(exam_code_id=c.id)

    assert _is_chest(session, code("nom-rx", "XR-CHEST"))
    assert _is_chest(session, code("nom-rx", "XR-CHESTBED"))
    assert not _is_chest(session, code("nom-rx", "XR-KNEE"))
    assert not _is_chest(session, code("other-system", "XR-CHEST"))
    assert not _is_chest(session, None)


def test_heavy_edge_enhancement_gives_no_width():
    # overshoot or a sub-pixel 10-90 % rise: the width is the processing's
    m = metrics.measure(phantom(halo=3.0))
    assert m["edge_mm"] is None and m["edge_anisotropy"] is None and m["edge_note"] == "processing"
    assert m["halo"] > 0.5
    plain = metrics.measure(phantom())
    assert plain["edge_note"] is None and plain["edge_mm"] > 0


def test_air_between_fingers_is_not_clipped_anatomy():
    ds = phantom(slots=True)
    raw, disp, _ = metrics.display(ds)
    closed, _ = metrics.anatomy_mask(disp, metrics.field_box(ds, disp))
    assert (disp[closed] <= 0.003).mean() > 0.02  # the closing folds the gaps into the anatomy
    assert metrics.measure(ds)["clip_black"] < 0.002


def test_field_contact_is_read_inside_a_bright_edge_strip():
    m = metrics.measure(phantom(strip=True))
    assert m["anatomy_box"][3] == 512 and m["touches"]["right"] < 0.05  # the strip is not contact
    t = metrics.measure(phantom(cut=True))["touches"]
    assert t["bottom"] > 0.5 and t["right"] > 0.5 and t["top"] < 0.05


def test_a_hand_reaching_two_field_sides_is_cut_off():
    vals = {"noise": 0.0115, "edge_mm": 0.5, "cnr": 20, "halo": 0.1, "unused_frac": 0.0}
    two = {"di": 0.0, "limb_end": True, "touches": {"top": 0.0, "bottom": 0.87, "left": 0.0, "right": 0.85}}
    r = score.score(vals, two, _hist())
    assert r["suggestions"][0]["code"] == "cut_off" and r["suggestions"][0]["severity"] == 3
    assert "bottom and right" in r["suggestions"][0]["text"] and r["subscores"]["framing"] <= 10
    assert "collimate" not in [x["code"] for x in r["suggestions"]]  # the field is too small, not large
    band = {**two, "touches": {"top": 1.0, "bottom": 0.35, "left": 0.09, "right": 0.09}}  # a ruler
    assert not score.score(vals, band, _hist())["suggestions"]
    no_bg = {**two, "background": False}  # no background: the whole field reads as anatomy
    assert not score.score(vals, no_bg, _hist())["suggestions"]
    one = {**two, "touches": {"top": 0.0, "bottom": 0.53, "left": 0.0, "right": 0.02}}  # the forearm
    assert not score.score(vals, one, _hist())["suggestions"]
    knee = {**two, "limb_end": False}  # crosses two sides by design
    assert not score.score(vals, knee, _hist())["suggestions"]


def test_a_rotated_images_padding_is_not_anatomy():
    m = metrics.measure(phantom(padded=True))
    corner = [(y, x) for y, x in m["edge_points"] if y + x < 130 or y + x > 2 * 512 - 130]
    assert not corner  # the padding's straight edge is not an anatomy edge
    assert all(y + x > 100 for y, x in m["noise_tiles"])


def test_detector_clipping():
    m = metrics.measure(phantom(clip=True))
    assert m["clip_raw"] > 0.005
    assert metrics.measure(phantom())["clip_raw"] == 0


def test_preview_is_a_png():
    data = png.preview(metrics.measure(phantom()))
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 1000


def test_not_measurable_without_pixels():
    ds = phantom()
    del ds.PixelData
    with pytest.raises(metrics.NotMeasurable):
        metrics.measure(ds)


# ------------------------------------------------------------------------------ indicators


def test_iec_deviation_index_from_ei_and_target():
    ds = Dataset()
    ds.ExposureIndex, ds.TargetExposureIndex = "400", "200"
    ind = indicator(ds)
    assert ind["source"] == "iec" and ind["di"] == pytest.approx(3.01, abs=0.01)


def test_an_ei_without_a_target_gives_no_di_but_is_kept():
    ds = Dataset()  # Siemens Fluorospot Compact with no target configured
    ds.ExposureIndex, ds.TargetExposureIndex, ds.DeviationIndex = "1750", "0", "0"
    ind = indicator(ds)
    assert ind["di"] is None and ind["source"] is None and ind["ei"] == 1750.0
    from dozimetrix.reports.exposure import deviation_index, stored_di
    assert stored_di(0.0, 0.0) is None and stored_di(5.0, 250.0) == 5.0
    assert stored_di(0.3, None) == 0.3  # no target stated: the device's DI stands
    assert deviation_index(0.0, 1750.0, 0.0) is None


def test_ge_dei_from_the_private_block():
    ds = Dataset()
    block = ds.private_block(0x0011, "GEMS_GDXE_FALCON_04", create=True)
    block.add_new(0x33, "DS", "0.18")
    block.add_new(0x37, "DS", ["0.20", "0.61"])  # a lateral C-spine's limits: not around 1
    block.add_new(0x12, "LT", "SMALL_PEDIATRIC")
    ind = indicator(ds)
    # the target is the limits' geometric centre (0.349): DI 10·log10(0.18/0.349)
    assert ind["source"] == "ge_dei" and ind["di"] == pytest.approx(-2.88, abs=0.01)
    assert ind["di_limits"] == pytest.approx([-2.42, 2.42], abs=0.01)
    assert ind["size_class"] == "SMALL_PEDIATRIC" and action(ind["di"], ind["di_limits"]) == \
        "under"  # below GE's lower limit, not TG-116's repeat (< -3)
    block[0x33].value = "1.06"  # 3x the centre: GE's own band says too much
    over = indicator(ds)
    assert over["di"] == pytest.approx(4.83, abs=0.01) and action(over["di"]) == "excessive"
    assert action(0.0) == "target" and action(2.0) == "over" and action(3.5) == "excessive"
    assert action(-1.5) == "under" and action(None) is None
    block[0x37].value = ["-1", "-1"]  # long-length protocol: no limits, so no target either
    none = indicator(ds)
    assert none["source"] == "ge_dei" and none["di"] is None and none["dei"] == 1.06


def test_only_original_presentation_images_are_eligible():
    assert eligible(DX, {"image_type": ["ORIGINAL", "PRIMARY"]})
    assert not eligible(DX, {"image_type": ["DERIVED", "SECONDARY"]})
    assert not eligible("1.2.840.10008.5.1.4.1.1.1.1.1", {})  # for processing
    assert not eligible("1.2.840.10008.5.1.4.1.1.7", {})  # secondary capture


# --------------------------------------------------------------------------------- scoring


class _Row:
    def __init__(self, i, noise, mas=4.0):
        self.id, self.noise, self.edge_mm, self.cnr = i, noise, 0.5, 20.0
        self.halo, self.unused_frac, self.mas, self.kvp = 0.1, 0.1, mas, 60.0


def _hist(n=40):
    return [_Row(i, 0.010 + 0.0001 * i) for i in range(n)]


def test_no_level_until_the_baseline_is_big_enough():
    vals = {"noise": 0.011, "edge_mm": 0.5, "cnr": 20, "halo": 0.1, "unused_frac": 0.1}
    r = score.score(vals, {"di": 0.0}, _hist(score.MIN_N - 1))
    assert r["level"] is None and r["subscores"] == {"exposure": 100}


def test_a_typical_image_is_good_and_a_noisy_one_is_marked_down():
    typical = {"noise": 0.0115, "edge_mm": 0.5, "cnr": 20, "halo": 0.1, "unused_frac": 0.1}
    r = score.score(typical, {"di": 0.0}, _hist())
    assert r["level"] >= 4 and not r["suggestions"]
    noisy = {**typical, "noise": 0.03}
    r = score.score(noisy, {"di": -1.6, "mas": 4.0}, _hist())
    assert r["subscores"]["noise"] == 0 and r["level"] <= 2
    assert r["suggestions"][0]["code"] == "raise_mas"


def test_dose_above_target_with_low_noise_suggests_less_mas():
    vals = {"noise": 0.010, "edge_mm": 0.5, "cnr": 20, "halo": 0.1, "unused_frac": 0.1}
    r = score.score(vals, {"di": 2.0, "mas": 8.0}, _hist())
    assert any(s["code"] == "reduce_mas" for s in r["suggestions"])


def test_a_ge_dei_out_of_band_counts_only_when_the_noise_agrees():
    vals = {"noise": 0.0105, "edge_mm": 0.5, "cnr": 20, "halo": 0.1, "unused_frac": 0.1}
    ge = {"di_source": "ge_dei", "di_limits": [-2.4, 2.4], "mas": 4.0}
    r = score.score(vals, {**ge, "di": -6.5}, _hist())  # typical noise: GE's region, not dose
    assert r["di_action"] == "repeat" and r["di_confirmed"] is False
    assert r["subscores"]["exposure"] == 100 and r["level"] == 5
    assert [s["code"] for s in r["suggestions"]] == ["check_di"]
    r = score.score({**vals, "noise": 0.03}, {**ge, "di": -6.5}, _hist())  # and grainy: real
    assert r["di_confirmed"] is True and r["subscores"]["exposure"] == 10
    assert r["suggestions"][0]["code"] == "underexposed"
    young = score.score(vals, {**ge, "di": 5.0}, _hist(score.MIN_N - 1))  # nothing to compare
    assert young["di_confirmed"] is None and young["level"] is None
    assert [(s["code"], s["severity"]) for s in young["suggestions"]] == [("reduce_mas", 2)]
    iec = score.score(vals, {"di": -6.5, "di_source": "iec", "mas": 4.0}, _hist())
    assert iec["di_confirmed"] is True and iec["subscores"]["exposure"] == 10  # IEC: trusted


def test_an_ei_well_above_the_exams_usual_suggests_less_mas_without_a_tg116_action():
    hist = _hist()
    for r in hist:
        r.ei = 400.0
    vals = {"noise": 0.0101, "edge_mm": 0.5, "cnr": 20, "halo": 0.1, "unused_frac": 0.1}
    r = score.score(vals, {"ei": 1750.0, "mas": 4.0}, hist)
    assert r["di_action"] is None and r["ei_rel"]["median"] == 400.0
    assert r["ei_rel"]["db"] == pytest.approx(6.41, abs=0.01) and r["level"] == 5
    assert [s["code"] for s in r["suggestions"]] == ["reduce_mas"]
    usual = score.score(vals, {"ei": 450.0, "mas": 4.0}, hist)
    assert not usual["suggestions"]


def test_processing_is_shown_but_not_part_of_the_level():
    vals = {"noise": 0.0105, "edge_mm": 0.5, "cnr": 20, "halo": 0.9, "unused_frac": 0.1}
    r = score.score(vals, {"di": 0.0}, _hist())
    assert r["subscores"]["processing"] == 0 and r["level"] == 5 and not r["suggestions"]


def test_baseline_keys_fall_back_to_anatomy_and_view():
    class E:
        anatomy, view = "Knee joint", "AP"
    fine, coarse = score.baseline_keys(2, E(), None, "MEDIUM_PEDIATRIC")
    assert coarse == "d2|aKNEE_JOINT|AP" and fine == coarse + "|cMEDIUM_PEDIATRIC"


def test_baseline_size_band_one_label_whatever_the_source():
    class B:
        exam_code_id, projection, name_kind, name_lo, name_hi = 7, "PA", "weight", 50.0, 80.0
        weight_eu, age_eu = "50-80kg", "18y+"
    info = {"weight": {"50-80kg": (50.0, 80.0, "")}, "age": {"18y+": (216.0, float("inf"), "")}}
    named, _ = score.baseline_keys(1, None, B(), None, "weight", info)
    B.name_kind = None
    patient, _ = score.baseline_keys(1, None, B(), None, "weight", info)
    assert named == patient == "d1|x7|PA|kg50-80"
    # a head exam goes by age; open-ended band
    assert score.baseline_keys(1, None, B(), None, "age", info)[0] == "d1|x7|PA|mo216-"
    # a body exam without a recorded weight does not fall back to the age band
    B.weight_eu = None
    assert score.baseline_keys(1, None, B(), None, "weight", info)[0] == "d1|x7|PA|_"


# ----------------------------------------------------------------------------------- cache


def test_cache_keeps_files_private_and_prunes_by_age(tmp_path):
    c = iqcache.ImageCache(tmp_path / "ic")
    src = tmp_path / "x.dcm"
    src.write_bytes(b"x")
    p = c.put_file(src, "1.2.3", "1.2.3.4")
    assert p.is_file() and not src.exists() and (p.stat().st_mode & 0o777) == 0o600
    assert (p.parent.stat().st_mode & 0o777) == 0o700 and c.has("1.2.3", "1.2.3.4")
    old = time.time() - 2 * 86400
    os.utime(p, (old, old))
    assert c.prune() == 1 and not p.parent.exists()


# ------------------------------------------------------------------- import hook and scorer


def _import(session, ds):
    from dozimetrix.ingest.parse import parse
    from dozimetrix.ingest.store import Store

    return Store(session, SECRET, source="test").store(parse(ds))


def test_a_flagged_device_queues_the_study_and_keeps_its_image(session):
    from dozimetrix.db.models import Device, IqRequest

    r = _import(session, phantom(study_uid="1.2.3.710", sop="1.2.3.710.1"))
    assert r.status == "imported" and r.keep_image is None  # device not flagged
    dev = session.scalar(select(Device).where(Device.station_name == "ROOM1"))
    dev.image_quality = True
    session.flush()
    r = _import(session, phantom(study_uid="1.2.3.710", sop="1.2.3.710.2"))
    assert r.keep_image == ("1.2.3.710", "1.2.3.710.2")
    reqs = session.scalars(select(IqRequest).where(IqRequest.study_id == r.study_id)).all()
    assert len(reqs) == 1 and reqs[0].status == "pending" and reqs[0].source == "ingest"
    r = _import(session, phantom(study_uid="1.2.3.710", sop="1.2.3.710.3"))
    assert len(session.scalars(select(IqRequest).where(
        IqRequest.study_id == r.study_id)).all()) == 1  # one request while one waits


def test_the_spool_worker_moves_a_kept_image_into_the_cache(tmp_path):
    from dozimetrix.db.migrate import upgrade
    from dozimetrix.db.models import Device
    from dozimetrix.db.session import make_engine, make_sessionmaker
    from dozimetrix.net.spool import Spool, SpoolWorker

    url = f"sqlite:///{tmp_path / 'sw.sqlite3'}"  # its own database: the worker commits
    upgrade(url)
    maker = make_sessionmaker(make_engine(url))
    with maker() as s:
        _import(s, phantom(study_uid="1.2.3.720", sop="1.2.3.720.1"))
        for d in s.scalars(select(Device).where(Device.station_name == "ROOM1")):
            d.image_quality = True
        s.commit()
    spool = Spool(tmp_path / "spool")
    ds = phantom(study_uid="1.2.3.720", sop="1.2.3.720.2")
    spool.write("1.2.3.720.2", lambda p: ds.save_as(p, enforce_file_format=True))
    w = SpoolWorker(spool, maker, SECRET, image_cache=tmp_path / "ic")
    assert w.drain() == 1
    assert iqcache.ImageCache(tmp_path / "ic").has("1.2.3.720", "1.2.3.720.2")
    assert not list(spool.incoming.iterdir())


def test_the_scorer_scores_cached_images_and_levels_them_once_the_baseline_fills(
        tmp_path, session):
    from dozimetrix.config import Settings
    from dozimetrix.db.models import Device, ImageQuality, Study
    from dozimetrix.imagequality import runner

    c = iqcache.ImageCache(tmp_path / "imagecache")
    study_uid = "1.2.3.730"
    for i in range(score.MIN_N + 2):
        ds = phantom(study_uid=study_uid, sop=f"{study_uid}.{i + 1}", seed=i,
                     noise=20 if i < score.MIN_N + 1 else 60, size=384)
        if i == 0:
            _import(session, ds)
            dev = session.scalar(select(Device).where(Device.station_name == "ROOM1"))
            dev.image_quality = True
            session.flush()
        else:
            _import(session, ds)
        c.put_dataset(ds, study_uid, ds.SOPInstanceUID)
    st = session.scalar(select(Study).where(Study.study_uid == study_uid))
    out = runner.process(session, st.id, c, Settings(data_dir=tmp_path))
    assert out["scored"] == score.MIN_N + 2 and out["failed"] == 0
    rows = session.scalars(select(ImageQuality).where(ImageQuality.study_id == st.id)
                           .order_by(ImageQuality.id)).all()
    assert all(r.status == "done" and r.event_id is not None for r in rows)
    assert rows[0].level is None  # scored before the baseline existed
    runner.relevel(session, only_unlevelled=True, say=lambda _m: None)
    assert all(r.level is not None for r in rows)
    noisy = next(r for r in rows if r.sop_instance_uid.endswith(f".{score.MIN_N + 2}"))
    typical = [r for r in rows if r is not noisy]
    assert all(r.level == 5 for r in typical)  # alike: none marked down for noise of ranks
    assert noisy.subscores["noise"] == 0 and noisy.level <= 2
    assert any(s["code"] == "raise_mas" for s in noisy.suggestions)
    assert c.path(study_uid, noisy.sop_instance_uid, ".png").is_file()
    dev.image_quality = False
    session.flush()


def test_images_that_fall_back_to_the_coarse_baseline_still_count_in_their_own(session):
    """Two size bands too small on their own share the coarse baseline; scoring again must not
    move an image out of its own band (the band would never fill)."""
    from dozimetrix.db.models import ImageQuality, Study
    from dozimetrix.imagequality import runner

    _import(session, phantom(study_uid="1.2.3.740", sop="1.2.3.740.1"))
    st = session.scalar(select(Study).where(Study.study_uid == "1.2.3.740"))
    coarse = "d9|x1|AP"
    for i in range(score.MIN_N + 4):
        fine = f"{coarse}|{'a1-5y' if i % 2 else 'a6-18y'}"
        session.add(ImageQuality(
            study_id=st.id, sop_instance_uid=f"1.2.3.740.9.{i}", status="done", algo_version=1,
            baseline_key=fine, noise=0.01, edge_mm=0.3, cnr=20.0, halo=0.1, unused_frac=0.1,
            metrics={"keys": [fine, coarse], "ctx": {}}))
    session.flush()
    for _ in range(2):
        runner.relevel(session, say=lambda _m: None)
    rows = session.scalars(select(ImageQuality).where(ImageQuality.study_id == st.id)).all()
    assert all(r.baseline_key.startswith(coarse + "|") for r in rows)
    assert all(r.metrics["score"]["baseline"] == coarse for r in rows)
    assert all(r.baseline_n == score.MIN_N + 3 and r.level is not None for r in rows)


def test_match_event_by_time_and_kv_for_a_dose_report_study():
    from dozimetrix.imagequality.runner import match_event

    class E:
        def __init__(self, uid, t, kv):
            self.event_uid, self.event_datetime, self.kvp, self.id = uid, t, kv, uid
    t0 = dt.datetime(2025, 11, 6, 10, 15, 0)
    evs = [E("a", t0 - dt.timedelta(seconds=40), 60), E("b", t0 + dt.timedelta(seconds=2), 60)]
    ds = phantom()
    assert match_event(ds, evs).event_uid == "b"
    ds.IrradiationEventUID = "a"
    assert match_event(ds, evs).event_uid == "a"


# ------------------------------------------------------------------------------------- API


def test_api_evaluate_is_admin_only_and_refuses_a_second_run(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from dozimetrix.api.app import create_app
    from dozimetrix.config import Settings
    from dozimetrix.db.migrate import upgrade
    from dozimetrix.db.models import IqRequest, Study, User
    from dozimetrix.db.session import make_engine, make_sessionmaker
    from dozimetrix.imagequality import runner
    from dozimetrix.security import hash_password

    url = f"sqlite:///{tmp_path / 'iq.sqlite3'}"
    upgrade(url)
    engine = make_engine(url)
    with make_sessionmaker(engine)() as s:
        s.add_all([User(username="v", password_hash=hash_password("viewer-pass-1"), roles="viewer"),
                   User(username="a", password_hash=hash_password("admin-pass-12"),
                        roles="viewer,admin")])
        from dozimetrix.seeds.loader import load_all

        load_all(s)
        s.add(Study(study_uid="9.9", modality="DX", source_kind="header", n_events=0))
        s.add(Study(study_uid="9.8", modality="CT", source_kind="ct_rdsr", n_events=0))
        s.commit()
        dx = s.scalar(select(Study.id).where(Study.study_uid == "9.9"))
        ct = s.scalar(select(Study.id).where(Study.study_uid == "9.8"))
    spawned = []
    monkeypatch.setattr(runner, "spawn", lambda settings, extra: spawned.append(extra))
    client = TestClient(create_app(Settings(database_url=url, data_dir=tmp_path), engine=engine,
                                   secret=SECRET))

    def login(u, p):
        client.cookies.clear()
        assert client.post("/api/login", json={"username": u, "password": p}).status_code == 200
    login("v", "viewer-pass-1")
    assert client.post(f"/api/studies/{dx}/image-quality").status_code == 403
    body = client.get(f"/api/studies/{dx}").json()["image_quality"]
    assert body["images"] == [] and body["request"] is None
    login("a", "admin-pass-12")
    assert client.post(f"/api/studies/{ct}/image-quality").status_code == 400
    assert client.post(f"/api/studies/{dx}/image-quality").status_code == 202
    assert spawned == [["--pending"]]
    assert client.post(f"/api/studies/{dx}/image-quality").status_code == 409
    with make_sessionmaker(engine)() as s:
        assert s.scalar(select(IqRequest.status).where(IqRequest.study_id == dx)) == "pending"
    assert client.get(f"/api/studies/{dx}").json()["image_quality"]["request"]["status"] == \
        "pending"
    assert client.get(f"/api/studies/{dx}/image-quality/1/preview.png").status_code == 404
