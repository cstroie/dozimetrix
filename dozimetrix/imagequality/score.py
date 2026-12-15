"""From measurements to sub-scores, a level and suggestions (see docs/image-quality.md).

**Relative, by design (until readers' grades anchor it).** Noise, sharpness, contrast and halo
of a processed image only compare with images of the same exam, projection, patient size and
processing, so each is read as a percentile of its **baseline**: the scored images of the same
physical device, exam (else anatomy), projection (else view) and size band (the band the
protocol states, else the patient's band of the exam's type, weight or age, else the console's
size class), falling back to
the same group without the size band when that has fewer than MIN_N images.

A sub-score is 100 up to one scale worse than the baseline's median and falls linearly to 0
at four scales, the scale being the baseline's robust spread (1.4826·MAD) but at least a
tenth of the median: a typical image scores 100, only an image clearly outside the usual
spread is marked down. Two parts are absolute:

* exposure: the image's DI (IEC, or GE's DEI converted) by the AAPM TG-116 actions, the share
  of the anatomy burned out at the detector, and, without any DI, how much noisier the image
  is than its baseline's noise-vs-mAs line predicts (under-exposure the processing hid);
* clipping by the window (soft tissue or bone lost on the display) caps the contrast score.

overall = (mean + minimum) / 2 of the sub-scores present; levels at 85 / 70 / 50 / 30.
"""

from __future__ import annotations

import math
import re

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .indicator import action

MIN_N = 20
HISTORY = 400  # baseline images read (the newest)
LEVELS = {5: "Excellent", 4: "Good", 3: "Acceptable", 2: "Limited", 1: "Poor"}
CUTS = ((85, 5), (70, 4), (50, 3), (30, 2))
# relative sub-scores: column of ImageQuality, True when a low value is good
RELATIVE = {"noise": ("noise", True), "sharpness": ("edge_mm", True),
            "contrast": ("cnr", False), "processing": ("halo", True),
            "framing": ("unused_frac", True)}
# shown, but not part of the level: the processing (edge enhancement) is set per protocol on
# the console, not chosen per exposure, so its spread within an exam reflects the anatomy; it is
# a per-protocol finding (GE Discovery, 2026-12: enhancement gains constant within each protocol)
INFO_ONLY = {"processing"}
# the least scale a difference is measured in: (share of the median, absolute)
FLOOR = {"noise": (0.10, 0.0), "sharpness": (0.10, 0.02), "contrast": (0.10, 0.0),
         "processing": (0.15, 0.02), "framing": (0.0, 0.05)}
# a chest field reaching further than this below the lung bases (metrics.lung_base, which finds
# about the costophrenic angles): the upper abdomen in the beam. Heuristic, uncalibrated.
BELOW_LUNGS_MM = 50.0
# a limb's end (hand, foot, digits) reaching this share of two field sides or more: cut off.
# A side covered from end to end (CUT_FULL) is not counted: a hand or foot is narrower than the
# side, so that is a ruler or positioning aid along it, or a field with no background found
CUT_TOUCH = 0.3
CUT_FULL = 0.95
EI_REL_HIGH = 3.0  # dB above the exam's usual EI (2x) before a dose note, without a target
DI_SCORE = {"target": 100, "over": 75, "under": 55, "excessive": 35, "repeat": 10}


def _clean(s) -> str:
    return re.sub(r"[^A-Za-z0-9_.:+-]", "_", str(s or "?"))[:28]


def size_label(kind: str, lo: float | None, hi: float | None) -> str:
    """One label per size band, whichever source gave it: "kg50-80", "mo132-180", "kg110-"."""
    unit = "kg" if kind == "weight" else "mo"
    top = "" if hi is None or math.isinf(hi) else f"{hi:g}"
    return f"{unit}{lo or 0:g}-{top}"


def baseline_keys(device_id: int, event, band, size_class: str | None,
                  kind: str | None = None, bands: dict | None = None) -> tuple[str, str]:
    """(fine, coarse) baseline keys of an exposure.

    The size band is the one the protocol name states, else the patient's own band of the
    exam's type (``kind``: ICRP 135, head exams by age, the rest by weight; ``bands`` is
    rxgroup.Describer.info), else the console's size class. Both sources give the same label
    for the same band. A patient band of the other type is never used: whether a weight was
    recorded must not decide which images an image is compared with."""
    exam = f"x{band.exam_code_id}" if band is not None and band.exam_code_id else \
        f"a{_clean((event.anatomy if event is not None else None) or '?').upper()}"
    proj = (band.projection if band is not None and band.projection else None) or \
        (event.view if event is not None else None) or "?"
    coarse = f"d{device_id}|{exam}|{_clean(proj).upper()}"
    size = None
    if band is not None:
        if band.name_kind:
            size = size_label(band.name_kind, band.name_lo, band.name_hi)
        elif kind in ("weight", "age") and bands:
            key = band.weight_eu if kind == "weight" else band.age_eu
            got = bands.get(kind, {}).get(key) if key else None
            if got:
                size = size_label(kind, got[0], got[1])
    if size is None and size_class:
        size = f"c{size_class}"
    return f"{coarse}|{_clean(size)}", coarse


def _gradeable():
    """Not an image a reader marked "not gradeable" (grade 0: a test shot, the wrong image):
    it stays out of every baseline (from the next relevel on)."""
    from ..db.models import ImageGrade
    from ..db.models import ImageQuality as IQ

    return ~IQ.sop_instance_uid.in_(select(ImageGrade.sop_instance_uid)
                                    .where(ImageGrade.grade == 0))


def history(session: Session, key: str, exclude_id: int | None = None) -> list:
    from ..db.models import Event
    from ..db.models import ImageQuality as IQ

    q = (select(IQ.id, IQ.noise, IQ.edge_mm, IQ.cnr, IQ.halo, IQ.unused_frac, Event.mas,
                Event.kvp, Event.exposure_index.label("ei"))
         .outerjoin(Event, Event.id == IQ.event_id)
         .where(IQ.baseline_key == key, IQ.status == "done", _gradeable())
         .order_by(IQ.id.desc()).limit(HISTORY))
    return [r for r in session.execute(q).all() if r.id != exclude_id]


def pick_baseline(session: Session, fine: str, coarse: str,
                  exclude_id: int | None = None) -> tuple[str, list]:
    """The baseline used: the fine one when it holds MIN_N images, else the coarse one when it
    does, else the fine one (too small: no level yet)."""
    h = history(session, fine, exclude_id)
    if len(h) >= MIN_N or fine == coarse:
        return fine, h
    hc = _coarse_history(session, coarse, exclude_id)
    return (coarse, hc) if len(hc) >= MIN_N else (fine, h)


def _coarse_history(session: Session, coarse: str, exclude_id: int | None) -> list:
    from ..db.models import Event
    from ..db.models import ImageQuality as IQ

    q = (select(IQ.id, IQ.noise, IQ.edge_mm, IQ.cnr, IQ.halo, IQ.unused_frac, Event.mas,
                Event.kvp, Event.exposure_index.label("ei"))
         .outerjoin(Event, Event.id == IQ.event_id)
         .where(or_(IQ.baseline_key == coarse,
                    IQ.baseline_key.like(coarse.replace("_", r"\_") + "|%", escape="\\")),
                IQ.status == "done", _gradeable())
         .order_by(IQ.id.desc()).limit(HISTORY))
    return [r for r in session.execute(q).all() if r.id != exclude_id]


def robust_z(value: float, values: list[float], low_good: bool, floor: tuple[float, float]) -> float:
    """How far ``value`` is on the bad side of the baseline: (value - median) / scale, where
    scale = max(1.4826·MAD, relative floor × |median|, absolute floor); positive = worse. The
    floor keeps trivial differences in a tight baseline from counting."""
    vs = sorted(values)
    n = len(vs)
    med = vs[n // 2] if n % 2 else (vs[n // 2 - 1] + vs[n // 2]) / 2
    dev = sorted(abs(v - med) for v in vs)
    mad = dev[n // 2] if n % 2 else (dev[n // 2 - 1] + dev[n // 2]) / 2
    scale = max(1.4826 * mad, floor[0] * abs(med), floor[1], 1e-12)
    z = (value - med) / scale
    return z if low_good else -z


def sub_from_z(z: float) -> float:
    """100 up to one scale worse than the median, 0 at four."""
    return 100.0 if z <= 1 else max(0.0, 100.0 - (z - 1) / 3 * 100.0)


def noise_line(hist: list) -> tuple[float, float, float] | None:
    """log(noise) = a + b·log(mAs) over the baseline: (a, b, residual sd), or None."""
    pts = [(math.log(r.mas), math.log(r.noise)) for r in hist
           if r.mas and r.mas > 0 and r.noise and r.noise > 0]
    if len(pts) < MIN_N:
        return None
    n = len(pts)
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    b = sum((x - mx) * (y - my) for x, y in pts) / sxx if sxx > 1e-9 else 0.0
    a = my - b * mx
    sd = math.sqrt(sum((y - a - b * x) ** 2 for x, y in pts) / max(n - 2, 1))
    return a, b, sd


def score(values: dict, ctx: dict, hist: list) -> dict:
    """Sub-scores, overall, level (None while the baseline is small) and suggestions.

    ``values``: noise, edge_mm, cnr, halo, unused_frac (this image); ``ctx``: di, di_limits,
    di_source, clip_raw, clip_black, clip_white, offset, anisotropy, kvp, mas, time_s, and the
    percentiles of kV / mAs in the device's same exam when known (``kvp_share``, ``mas_share``).
    """
    n = len(hist)
    subs: dict[str, float] = {}
    zs: dict[str, float] = {}
    if n >= MIN_N:
        for name, (col, low_good) in RELATIVE.items():
            v = values.get(col)
            base = [getattr(r, col) for r in hist if getattr(r, col) is not None]
            if v is None or len(base) < MIN_N:
                continue
            zs[name] = robust_z(v, base, low_good, FLOOR[name])
            subs[name] = sub_from_z(zs[name])

    # exposure (absolute)
    exp = []
    act = action(ctx.get("di"), ctx.get("di_limits"))
    resid_z = None
    if n >= MIN_N and ctx.get("mas") and values.get("noise"):
        line = noise_line(hist)
        if line and line[2] > 0:
            a, b, sd = line
            resid_z = (math.log(values["noise"]) - a - b * math.log(ctx["mas"])) / sd
    confirmed = True if act is None or act == "target" or ctx.get("di_source") != "ge_dei" \
        else _noise_agrees(act, zs.get("noise"), resid_z)  # None: nothing to compare yet
    used = act if confirmed is not False else None
    if used:
        exp.append(DI_SCORE[used])
    elif resid_z is not None:  # no (trusted) DI: the noise for the mAs given is the witness
        exp.append(100 if resid_z <= 1 else max(10.0, 100 - (resid_z - 1) * 35))
    clip_raw = ctx.get("clip_raw") or 0
    if clip_raw > 0.002:
        exp.append(max(10.0, 70 - clip_raw * 1000))
    ei_rel = _ei_vs_usual(ctx.get("ei"), hist) if act is None else None
    if exp:
        subs["exposure"] = min(exp)

    clip_disp = (ctx.get("clip_black") or 0) + (ctx.get("clip_white") or 0)
    if clip_disp > 0.05:
        cap = 50.0 if clip_disp <= 0.15 else 25.0
        subs["contrast"] = min(subs.get("contrast", 100.0), cap)
    off = ctx.get("offset") or (0, 0)
    if max(abs(off[0]), abs(off[1])) > 0.15 and "framing" in subs:
        subs["framing"] = min(subs["framing"], 60.0)
    if cut_sides(ctx) and "framing" in subs:  # a tight field that misses anatomy is no good frame
        subs["framing"] = min(subs["framing"], 10.0)

    level = overall = None
    rel = [k for k in subs if k in RELATIVE]
    if rel:  # a level needs the baseline; the absolute parts alone do not make one
        vals = [v for k, v in subs.items() if k not in INFO_ONLY]
        overall = (sum(vals) / len(vals) + min(vals)) / 2
        level = next((lv for cut, lv in CUTS if overall >= cut), 1)
    return {"subscores": {k: round(v) for k, v in subs.items()},
            "z": {k: round(v, 2) for k, v in zs.items()},
            "overall": None if overall is None else round(overall, 1), "level": level,
            "di_action": act, "di_confirmed": confirmed if act else None, "ei_rel": ei_rel,
            "noise_z": None if resid_z is None else round(resid_z, 2),
            "suggestions": suggestions(subs, ctx, used, resid_z, values,
                                       unconfirmed=act if confirmed is False else None,
                                       unchecked=confirmed is None, ei_rel=ei_rel,
                                       noise_z=zs.get("noise"))}


def cut_sides(ctx: dict) -> list[str]:
    """The field sides a limb's end reaches (see CUT_TOUCH), when it reaches two or more: the
    limb enters from one side, so a second one means anatomy left outside. [] otherwise."""
    if not ctx.get("limb_end") or ctx.get("background") is False:
        return []
    sides = [k for k, v in (ctx.get("touches") or {}).items() if CUT_TOUCH <= v < CUT_FULL]
    return sides if len(sides) >= 2 else []


def _ei_vs_usual(ei: float | None, hist: list) -> dict | None:
    """An EI with no target against the exam's usual EI on the same room: {"db", "median", "n"}
    (dB above the baseline's median EI). Not a TG-116 DI: the room's usual may itself be high;
    it says which exposures stand out from the room's own practice."""
    eis = sorted(e for e in (getattr(r, "ei", None) for r in hist) if e and e > 0)
    if not ei or ei <= 0 or len(eis) < MIN_N:
        return None
    med = eis[len(eis) // 2] if len(eis) % 2 else (eis[len(eis) // 2 - 1] + eis[len(eis) // 2]) / 2
    return {"db": round(10 * math.log10(ei / med), 2), "median": round(med, 1), "n": len(eis)}


def _noise_agrees(act: str, noise_z: float | None, resid_z: float | None) -> bool:
    """A vendor DI out of its band counts only when the image's noise says the same: under
    (or repeat) with noise above the exam's (robust z >= 1, or grainier than the mAs predicts),
    over (or excessive) with noise not above the exam's median. None without a baseline."""
    if noise_z is None and resid_z is None:
        return None
    if act in ("under", "repeat"):
        return (noise_z is not None and noise_z >= 1) or (resid_z is not None and resid_z > 1)
    return noise_z is not None and noise_z <= 0


def suggestions(subs: dict, ctx: dict, act: str | None, z: float | None,
                values: dict, unconfirmed: str | None = None,
                unchecked: bool = False, ei_rel: dict | None = None,
                noise_z: float | None = None) -> list[dict]:
    """What could be done better, most important first: {code, text, severity 1-3}.
    ``act`` is the DI action trusted; ``unconfirmed`` a vendor one the noise does not back;
    ``unchecked``: a vendor one with no baseline yet to check it against (advice kept, one
    severity lower, and said so)."""
    out: list[dict] = []
    exposure_codes = ("underexposed", "raise_mas", "reduce_mas")

    def add(code: str, text: str, sev: int) -> None:
        if unchecked and code in exposure_codes:
            text += " (GE index only: not yet checked against the noise, the baseline is building)"
            sev = max(1, sev - 1)
        out.append({"code": code, "text": text, "severity": sev})

    di = ctx.get("di")
    di_txt = "" if di is None else f" (DI {di:+.1f}{', GE DEI' if ctx.get('di_source') == 'ge_dei' else ''})"
    if unconfirmed:
        low = unconfirmed in ("under", "repeat")
        add("check_di", f"GE's exposure index is {'below' if low else 'above'} its protocol "
            f"limits{di_txt} but the image noise does not agree: check what the index region "
            "covered (weight-bearing or two-sided views, platform, collimation) before acting on it",
            1)
    noisy = subs.get("noise", 100) < 50
    if act == "repeat":
        add("underexposed", f"Severely under-exposed{di_txt}: AAPM TG-116 advises a repeat; "
            "check the AEC chamber selection and the patient's position over it", 3)
    elif act == "under" and noisy:
        add("raise_mas", f"Under-exposed and grainy for this exam{di_txt}: raise the mAs "
            "(noise falls with the square root of the dose: +40 % mAs, about -15 % noise)", 2)
    elif noisy and (z or 0) > 2 and act is None:
        add("raise_mas", "Grainier than this exam's images at the same mAs: possibly "
            "under-exposed (the processing evens out the brightness); raise the mAs, or check "
            "kV and the patient's thickness", 2)
    elif noisy and act in ("target", "over", "excessive"):
        add("noise_processing", f"Grainy although the detector dose is on target{di_txt}: check "
            "the processing (noise reduction, enhancement) and the exposure-indicator region", 1)
    elif noisy:
        add("raise_mas", "Grainier than most images of this exam: consider a higher mAs", 1)
    if act in ("over", "excessive") and not noisy:
        pct = (10 ** (di / 10) - 1) * 100 if di is not None else None
        more = f" about {pct:.0f} % more than needed" if pct and pct > 0 else ""
        add("reduce_mas", f"Detector dose above target{di_txt},{more}, with acceptable noise: "
            "the mAs can be reduced", 3 if act == "excessive" else 2)
    if ei_rel and ei_rel["db"] > EI_REL_HIGH and not noisy and (noise_z is None or noise_z <= 0):
        add("reduce_mas", f"Detector dose {10 ** (ei_rel['db'] / 10):.1f}x this exam's usual on "
            f"this room (EI {ctx['ei']:.0f} against a median {ei_rel['median']:.0f}; no target "
            "is configured), with low noise: the mAs can likely be reduced", 2)
    clip_raw = ctx.get("clip_raw") or 0
    if clip_raw > 0.002:
        add("burned_out", f"{clip_raw * 100:.1f} % of the anatomy is saturated at the detector "
            "(burned out): reduce the exposure, or check the collimation and the position", 3)
    clip_disp = (ctx.get("clip_black") or 0) + (ctx.get("clip_white") or 0)
    if clip_disp > 0.05:
        side = "soft tissue shown black" if (ctx.get("clip_black") or 0) >= \
            (ctx.get("clip_white") or 0) else "bone shown white"
        add("excess_contrast", f"Excessive contrast: {clip_disp * 100:.0f} % of the anatomy is "
            f"clipped by the window ({side}); raise the kV or use a wider-latitude processing", 2)
    elif subs.get("contrast", 100) < 50:
        high_kv = (ctx.get("kvp_share") or 0) > 0.6
        add("low_contrast", "Low anatomic contrast for this exam" + (
            ": the kV is high for it, lower it by 5-10 kV (mAs adjusted)" if high_kv
            else ": check for scatter (thick part without grid) and the processing"), 2)
    if subs.get("sharpness", 100) < 50:
        t = ctx.get("time_s")
        long_t = f" (exposure {t * 1000:.0f} ms)" if t and t >= 0.05 else ""
        motion = (ctx.get("anisotropy") or 1) > 1.8
        add("blur", ("Edges blurred along one direction: probable motion" if motion else
                     "Edges blurred for this exam") + long_t
            + "; immobilise, and shorten the time (higher mA, same mAs)", 2)
    if subs.get("framing", 100) < 50 and not cut_sides(ctx):  # a cut-off's low framing is the field too small
        uf = values.get("unused_frac") or 0
        add("collimate", f"Field larger than the anatomy ({uf * 100:.0f} % of the exposed area "
            "empty beyond 1 cm): collimate tighter", 2)
    cut = cut_sides(ctx)
    if cut:
        add("cut_off", f"Anatomy reaches the {' and '.join(cut)} edges of the field: part of it is "
            "probably outside; check the whole region is shown before accepting, and open the "
            "collimation on that side next time", 3)
    below = ctx.get("below_lungs_mm")
    if below is not None and below > BELOW_LUNGS_MM:
        add("collimate_bottom", f"Field reaches {below / 10:.1f} cm below the lung bases: the upper "
            "abdomen is irradiated for nothing; collimate at the bottom", 2)
    off = ctx.get("offset") or (0, 0)
    if max(abs(off[0]), abs(off[1])) > 0.15:
        add("centre", "Anatomy off the centre of the field: centre the beam on it", 1)
    out.sort(key=lambda s: -s["severity"])
    return out
