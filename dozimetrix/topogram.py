"""Water-equivalent diameter (Dw) estimated from the CT topogram, for SSDE when the scanner
reports none. An approximation: shown per study, labelled, never in statistics.

Method. A topogram row is a projection: its signal above the air background, summed across
the row, is proportional to the water-equivalent area of the patient at that z
(A_w = k · Σ (pixel − background) · column spacing). Dw(z) = 2·√(A_w/π), averaged over the
series' scan range. ``k`` is fitted per scanner model and kV against Dw computed from the axial
images (AAPM Report 220) of the same studies, and held to the topogram technique it was fitted
for. View independent: AP and lateral topograms give the same area.

Refused (``none:<reason>``, stored so a study is not fetched again) when: the device has no
calibration; the topogram's kV or tube current is not the calibrated one; the exam is a limb;
the topogram does not cover the whole scan range; or the result is outside a plausible range.

Validation, Siemens Emotion 16 (Dec 2026, k fitted on 40 studies, scored on 40 others): all
15 accepted held-out exams within ±10 % of the axial Dw (bias +1.8 %, SD 3.5 %, max 7.8 %);
about 40 % of exams accepted. Off by default: ``[ingest] topogram_dw = true``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

VERSION = "v1"
LIMB = re.compile(r"extrem|shoulder|umar|cot\b|elbow|knee|genunchi|hand|mana|foot|picior|wrist|ankle",
                  re.I)
DW_RANGE_MM = (60.0, 450.0)
MIN_AW_CM2 = 20.0  # thinner rows (edges of the patient) are left out of the mean, as in the fit


@dataclass(frozen=True)
class Calibration:
    name: str  # stored in wed_topo_method, e.g. emotion16_v1
    manufacturer: re.Pattern
    model: re.Pattern
    k: dict[int, float]  # kVp -> cm² per (count·mm)
    ma: frozenset[int]  # topogram tube currents the fit holds for


CALIBRATIONS = (
    Calibration("emotion16_" + VERSION, re.compile(r"siemens", re.I), re.compile(r"^emotion 16$", re.I),
                {110: 0.01639, 130: 0.01944}, frozenset({25})),
)


def calibration(manufacturer: str | None, model: str | None) -> Calibration | None:
    for c in CALIBRATIONS:
        if c.manufacturer.search(manufacturer or "") and c.model.search((model or "").strip()):
            return c
    return None


def is_topogram(ds) -> bool:
    return "LOCALIZER" in [str(v).upper() for v in (ds.get("ImageType") or [])]


@dataclass
class Profile:
    """A topogram reduced to per-row signal: what the estimate needs, no pixels kept."""
    z0: float  # patient z of row 0
    dz: float  # mm per row (z falls with the row index)
    signal: list[float]  # counts·mm per row
    valid: list[bool]  # row holds data (outside the scanned field the scanner writes 0)
    kvp: int
    ma: int


def profile(ds) -> Profile | str:
    """The topogram's row profile, or the reason it cannot be read."""
    try:
        import numpy as np
    except ImportError:
        return "numpy"
    ps, ipp = ds.get("PixelSpacing"), ds.get("ImagePositionPatient")
    if not (ps and ipp):
        return "geometry"
    try:
        a = ds.pixel_array.astype(float)
    except Exception:  # noqa: BLE001 – compressed without a decoder, or no pixel data
        return "pixels"
    active = a > 0
    if not active.any():
        return "empty"
    bg = int(np.bincount(a[active].astype(int)).argmax())  # air: the commonest non-zero value
    sig = np.where(active, a - bg, 0.0).sum(axis=1) * float(ps[1])
    return Profile(float(ipp[2]), float(ps[0]), [float(v) for v in sig],
                   [bool(v) for v in active.any(axis=1)],
                   int(round(float(ds.get("KVP") or 0))), int(round(float(ds.get("XRayTubeCurrent") or 0))))


def estimate(p: Profile, cal: Calibration, z_a: float, z_b: float, anatomy: str | None = None,
             step_mm: float = 5.0) -> tuple[float | None, str]:
    """(Dw mm, method) over the scan range z_a..z_b, or (None, "none:<reason>")."""
    if anatomy and LIMB.search(anatomy):
        return None, "none:anatomy"
    k = cal.k.get(p.kvp)
    if k is None:
        return None, "none:kv"
    if p.ma not in cal.ma:
        return None, "none:ma"
    lo, hi = min(z_a, z_b), max(z_a, z_b)
    n = len(p.signal)
    dws = []
    z = hi
    while z >= lo - 1e-6:
        r = int(round((p.z0 - z) / p.dz))
        if not 1 <= r < n - 1 or not all(p.valid[r - 1:r + 2]):
            return None, "none:coverage"
        aw = k * max(sum(p.signal[r - 1:r + 2]) / 3, 0.0)
        if aw >= MIN_AW_CM2:
            dws.append(2 * math.sqrt(aw / math.pi) * 10)
        z -= step_mm
    if not dws:
        return None, "none:empty"
    dw = sum(dws) / len(dws)
    if not DW_RANGE_MM[0] <= dw <= DW_RANGE_MM[1]:
        return None, "none:range"
    return round(dw, 1), cal.name


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def match_series(protocol: str | None, series: list[dict]) -> dict | None:
    """The axial series reconstructed from an event (Siemens: the description starts with the
    protocol name, then thickness and kernel). The one with most images when several do."""
    p = _norm(protocol)
    if not p:
        return None
    hits = [s for s in series if s.get("modality") == "CT"
            and re.match(re.escape(p) + r"(\s+\d|$)", _norm(s.get("description")))
            and not re.search(r"\b(spo|cor|sag|mpr|mip|vrt)\b", _norm(s.get("description")))]
    return max(hits, key=lambda s: s.get("instances") or 0) if hits else None


def store(session, study_uid: str, results: dict[int, tuple[float | None, str]]) -> int:
    """Write per-event results and recompute the study's SSDE. Returns events changed."""
    from sqlalchemy import select

    from . import ssde
    from .db.models import Event, Study

    sid = session.scalar(select(Study.id).where(Study.study_uid == study_uid))
    if sid is None:
        return 0
    n = 0
    for ev in session.scalars(select(Event).where(Event.study_id == sid, Event.id.in_(list(results)))):
        dw, method = results[ev.id]
        if (ev.wed_topo_mm, ev.wed_topo_method) != (dw, method):
            ev.wed_topo_mm, ev.wed_topo_method = dw, method
            n += 1
    ssde.update(session, [sid])
    return n
