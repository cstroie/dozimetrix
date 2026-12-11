"""Exposure indicators an image header carries, as one deviation index (DI).

* **IEC 62494-1** (Siemens, Philips, Canon, recent GE ...): Exposure Index (0018,1411), Target
  Exposure Index (0018,1412), Deviation Index (0018,1413). DI = 10·log10(EI/EI_T); ±1 is
  +26 %/-21 % detector exposure. AAPM TG-116 action levels: > +3 excessive, < -1 under-exposed
  (consult), < -3 repeat.
* **GE DEI** (private group ``GEMS_GDXE_FALCON_04``, found on the Discovery XR656 / Global 1
  Platform in 2026-12): Detected Exposure Index (0011,1033), a linear ratio of the anatomy's
  median count to what the AEC would give for that kV and grid (TG-116 appendix J); its
  protocol's lower/upper limits (0011,1037); compensated and uncompensated detector exposure
  (0011,1034/1035, µGy); median anatomy count (0011,1036); the console's patient size class
  (0011,1012). DI ≈ 10·log10(DEI): **an approximation** (the DEI's reference is GE's, not an
  IEC target), labelled ``ge_dei`` wherever it is shown.

Header only (no pixels, no numpy): also used at import to keep these values with the exposure.
"""

from __future__ import annotations

import math

GE_CREATOR = "GEMS_GDXE_FALCON_04"
GE_TAGS = {  # element (low byte) in the private block -> key
    0x33: "dei", 0x37: "dei_limits", 0x34: "cdexp_ugy", 0x35: "udexp_ugy",
    0x36: "anatomy_count", 0x12: "size_class",
}
TG116 = {"excessive": 3.0, "over": 1.0, "under": -1.0, "repeat": -3.0}


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def ge_private(ds) -> dict:
    """The GE exposure values of the image (empty when it has none)."""
    out: dict = {}
    try:
        block = ds.private_block(0x0011, GE_CREATOR)
    except (KeyError, ValueError):
        return out
    for elem, key in GE_TAGS.items():
        try:
            v = block[elem].value
        except KeyError:
            continue
        if key == "dei_limits":
            vals = [_f(x) for x in (v if isinstance(v, (list, tuple)) or
                                    v.__class__.__name__ == "MultiValue" else [v])]
            if len(vals) == 2 and None not in vals:
                out[key] = vals
        elif key == "size_class":
            s = str(v).strip()
            if s:
                out[key] = s[:32]
        else:
            x = _f(v)
            if x is not None:
                out[key] = x
    return out


def indicator(ds) -> dict:
    """{"di", "source", "ei", "ei_target", ...} of one image; ``di`` None when it carries none.
    IEC values win over a vendor's."""
    ei, tgt, di = (_f(ds.get(k)) for k in ("ExposureIndex", "TargetExposureIndex",
                                            "DeviationIndex"))
    if di is None and ei and tgt and ei > 0 and tgt > 0:
        di = 10 * math.log10(ei / tgt)
    if di is not None:
        return {"di": round(di, 2), "source": "iec", "ei": ei, "ei_target": tgt}
    ge = ge_private(ds)
    if ge.get("dei") and ge["dei"] > 0:
        out = {"di": round(10 * math.log10(ge["dei"]), 2), "source": "ge_dei", **ge}
        lim = ge.get("dei_limits")
        if lim and lim[0] > 0 and lim[1] > 0:
            out["di_limits"] = [round(10 * math.log10(lim[0]), 2),
                                round(10 * math.log10(lim[1]), 2)]
        return out
    return {"di": None, "source": None, **ge}


def action(di: float | None, limits: list[float] | None = None) -> str | None:
    """TG-116 reading of a DI: excessive | over | target | under | repeat (None without DI).
    A vendor's own limits, when given, replace the ±1 band."""
    if di is None:
        return None
    lo, hi = limits if limits else (TG116["under"], TG116["over"])
    if di > TG116["excessive"]:
        return "excessive"
    if di < TG116["repeat"]:
        return "repeat"
    if di > hi:
        return "over"
    if di < lo:
        return "under"
    return "target"
