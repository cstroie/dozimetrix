"""No-reference measurements of one processed (for-presentation) DX/CR image.

Everything is measured on the image **as displayed**: the modality LUT, then the first VOI
(window or LUT, the one the reader sees first), then MONOCHROME1 / INVERSE turned so that a high
value is bright, scaled to 0..1. Processing (multi-frequency enhancement, noise reduction) is
part of what is judged, so it is not undone.

* **field**: the exposed area (the image minus constant shutter borders and the DICOM shutter);
* **anatomy**: inside the field, what is not direct exposure: below the valley after the
  displayed histogram's lowest peak, when that peak is dark, flat and a real share of the field
  (``background_threshold``), else the whole field;
* **noise**: Immerkær's fast estimate (CVIU 1996), sigma = sqrt(pi/2) * sum|I*M| / (6(W-2)(H-2)),
  M = [[1,-2,1],[-2,4,-2],[1,-2,1]], per 64-pixel tile inside the anatomy (away from the skin
  line, no window-clipped pixel). The display curve shapes it (on a GE knee: 0.004 of the range
  in the dark soft tissue, 0.014 at mid-grey), so the figure is the median of the tiles whose
  mean is mid-grey (0.3-0.7, where the reader looks), else the most uniform fifth; the whole
  curve by level is kept. Cross-check: the median absolute finest diagonal Haar coefficient /
  0.6745 (Donoho & Johnstone 1994), structure included;
* **clipping**: the share of anatomy pixels at the detector's stored-value limit (burn-out) and
  at the display's black or white (soft tissue or bone lost to the window), the latter at least
  ``CLIP_INSIDE_MM`` inside the outline and without the gaps the mask's closing filled: the air
  at the edge and between fingers is black, and is not anatomy;
* **edges**: the strongest edges inside the anatomy (not the field border, not the skin line:
  points within a profile's length plus ``OUTLINE_MM`` of the anatomy's outline are left out;
  nor beside window-clipped pixels, which are side markers and burned-in text), a profile across
  each: 10-90 % rise distance in mm (Marziliano et al. 2002, as a width), its spread by edge
  direction (blur along one direction = motion), and the overshoot beyond the two plateaus as a
  share of the step (halo from edge enhancement). Beyond ``HALO_MAX``, or under one pixel, the
  width says how the image was processed, not how sharp it is: no width (``edge_note``);
* **contrast**: two classes of the anatomy (Otsu: soft tissue / bone): their difference over the
  noise (CNR), and the share of the display range the anatomy uses (2nd-98th percentile);
* **framing**: the empty part of the field around the anatomy (beyond 1 cm), anatomy touching
  the field border per side (read ``TOUCH_INSET_MM`` inside, past a thin bright strip along a
  detector or shutter edge), and the anatomy's centre against the field's;
* **chest** (``measure(ds, chest=True)``): the noise at lung level as well (tiles of displayed
  level 0.05-0.3, the lungs on a chest display), and how far the field reaches below the lung
  bases (``lung_base``: the lowest row of the dark region that holds the most lung).

Each is a number; what is good or bad for an exam comes from the baseline (score.py).
"""

from __future__ import annotations

import math

TILE = 64
MID = (0.3, 0.7)  # the displayed levels the noise is read at
EDGE_HALF = 12  # profile half length, pixels
MAX_EDGES = 600
DOWN = 4
OUTLINE_MM = 2.0  # edge points keep this far from the anatomy outline, beyond the profile
CLIP_INSIDE_MM = 2.0  # display clipping is counted this far inside the outline (not the air at it)
TOUCH_INSET_MM = 10.0  # the field sides' contact with the anatomy is read this far inside
HALO_MAX = 1.0  # overshoot beyond the step: the 10-90 % width is then the processing's, not a blur
LUNG = (0.05, 0.3)  # displayed levels of the lungs on a chest image
MAX_TILES = 400  # noise tiles kept for the preview: an even sample of those used


class NotMeasurable(Exception):
    pass


def _np():
    try:
        import numpy as np
    except ImportError:
        raise NotMeasurable("not installed: numpy (pip install 'dozimetrix[imagequality]')") \
            from None
    return np


# ----------------------------------------------------------------------------- display


def display(ds):
    """The image as the reader first sees it, float32 0..1, bright = attenuating."""
    np = _np()
    try:
        raw = ds.pixel_array
    except Exception as e:  # noqa: BLE001 – decoder missing, damaged data ...
        raise NotMeasurable(f"pixels not readable: {type(e).__name__}") from None
    if raw.ndim != 2:
        raise NotMeasurable(f"not a single grey image (shape {raw.shape})")
    from pydicom.pixels import apply_modality_lut, apply_voi_lut

    bits = int(ds.get("BitsStored") or 16)
    signed = int(ds.get("PixelRepresentation") or 0) == 1
    stored_max = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1
    identity = "ModalityLUTSequence" not in ds and \
        float(ds.get("RescaleSlope", 1) or 1) == 1 and float(ds.get("RescaleIntercept", 0) or 0) == 0
    mod = raw if identity else apply_modality_lut(raw, ds)
    lo, hi = _voi_range(ds, bits)
    try:
        disp = apply_voi_lut(mod, ds, index=0)
    except Exception:  # noqa: BLE001 – a malformed VOI: the full stored range instead
        disp, lo, hi = mod, float(np.min(mod)), float(np.max(mod))
    disp = disp.astype(np.float32)
    disp = (disp - lo) / max(hi - lo, 1e-6)
    np.clip(disp, 0, 1, out=disp)
    inverse = str(ds.get("PhotometricInterpretation", "")).upper() == "MONOCHROME1"
    if str(ds.get("PresentationLUTShape", "")).upper() == "INVERSE":
        inverse = not inverse
    if inverse:
        disp = 1.0 - disp
    return raw, disp, stored_max


def _voi_range(ds, bits: int) -> tuple[float, float]:
    """The output range of the first VOI transform (pydicom's convention)."""
    seq = ds.get("VOILUTSequence")
    if seq:
        desc = seq[0].get("LUTDescriptor")
        if desc is not None and len(desc) == 3:
            nbits = int(desc[2])
            return 0.0, float((1 << nbits) - 1)
    if ds.get("WindowWidth") is not None:
        signed = int(ds.get("PixelRepresentation") or 0) == 1
        if signed:
            return float(-(1 << (bits - 1))), float((1 << (bits - 1)) - 1)
        return 0.0, float((1 << bits) - 1)
    return 0.0, float((1 << bits) - 1)


# --------------------------------------------------------------------------- geometry


def _downsample(a, k: int):
    np = _np()
    h, w = (a.shape[0] // k) * k, (a.shape[1] // k) * k
    return a[:h, :w].reshape(h // k, k, w // k, k).mean(axis=(1, 3)).astype(np.float32)


def _shift_or(m, r: int):
    """Binary dilation by a (2r+1) square (no wrap-around at the borders)."""
    np = _np()
    h, w = m.shape
    p = np.pad(m, r, mode="constant", constant_values=False)
    out = np.zeros_like(m)
    for dy in range(2 * r + 1):
        for dx in range(2 * r + 1):
            out |= p[dy:dy + h, dx:dx + w]
    return out


def _erode(m, r: int):
    """Binary erosion by a (2r+1) square; outside the image counts as inside the mask."""
    np = _np()
    h, w = m.shape
    p = np.pad(m, r, mode="edge")
    out = np.ones_like(m)
    for dy in range(2 * r + 1):
        for dx in range(2 * r + 1):
            out &= p[dy:dy + h, dx:dx + w]
    return out


def _coarse_dilate(m, r: int):
    """Dilation by about r * DOWN pixels, done on the downsampled mask (a coarse cell is set
    when any of its pixels is: a thin mark is not lost)."""
    np = _np()
    h, w = m.shape
    hh, ww = -(-h // DOWN) * DOWN, -(-w // DOWN) * DOWN
    p = np.pad(m, ((0, hh - h), (0, ww - w)), mode="constant", constant_values=False)
    small = _shift_or(p.reshape(hh // DOWN, DOWN, ww // DOWN, DOWN).any(axis=(1, 3)), r)
    return small.repeat(DOWN, 0).repeat(DOWN, 1)[:h, :w]


def _coarse_erode(mask, r: int):
    """Erosion by r * DOWN pixels, done on the downsampled mask."""
    np = _np()
    small = _erode(mask[::DOWN, ::DOWN], r)
    up = small.repeat(DOWN, 0).repeat(DOWN, 1)[:mask.shape[0], :mask.shape[1]]
    return np.pad(up, ((0, mask.shape[0] - up.shape[0]), (0, mask.shape[1] - up.shape[1])),
                  mode="edge")


def otsu(values, bins: int = 256) -> float:
    np = _np()
    v = values[np.isfinite(values)]
    if v.size == 0:
        return 0.5
    hist, edges = np.histogram(v, bins=bins, range=(float(v.min()), float(v.max()) + 1e-6))
    p = hist.astype(np.float64) / max(hist.sum(), 1)
    centers = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(p)
    m = np.cumsum(p * centers)
    mt = m[-1]
    w1 = 1 - w0
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (mt * w0 - m) ** 2 / (w0 * w1)
    between[~np.isfinite(between)] = 0
    return float(centers[int(np.argmax(between))])


def field_box(ds, disp) -> tuple[int, int, int, int]:
    """(top, bottom, left, right), bottom/right exclusive: the image without constant borders
    (shutter padding) and inside a rectangular DICOM shutter."""
    np = _np()
    h, w = disp.shape
    top, bottom, left, right = 0, h, 0, w
    shape = str(ds.get("ShutterShape", "")).upper()
    if "RECTANGULAR" in shape:
        try:
            left = max(left, int(ds.ShutterLeftVerticalEdge) - 1)
            right = min(right, int(ds.ShutterRightVerticalEdge))
            top = max(top, int(ds.ShutterUpperHorizontalEdge) - 1)
            bottom = min(bottom, int(ds.ShutterLowerHorizontalEdge))
        except (AttributeError, TypeError, ValueError):
            pass
    sub = disp[top:bottom, left:right]
    # a border row/column is padding when it is (almost) constant
    rows = sub.std(axis=1) > 0.004
    cols = sub.std(axis=0) > 0.004
    if rows.any() and cols.any():
        r = np.flatnonzero(rows)
        c = np.flatnonzero(cols)
        top, bottom = top + int(r[0]), top + int(r[-1]) + 1
        left, right = left + int(c[0]), left + int(c[-1]) + 1
    if bottom - top < 64 or right - left < 64:
        raise NotMeasurable("no exposed field found")
    return top, bottom, left, right


def background_threshold(small) -> float | None:
    """The displayed value below which the field is direct exposure, or None when there is no
    such background: the valley after the histogram's lowest peak, if that peak is dark, flat
    and a real share of the field (Otsu alone splits bone from soft tissue instead)."""
    np = _np()
    hist, edges = np.histogram(small, bins=64, range=(0.0, 1.0))
    h = np.convolve(hist, np.ones(3) / 3, mode="same")
    n = small.size
    peak = None
    for i in range(len(h)):
        if h[i] >= 0.01 * n and (i == 0 or h[i] >= h[i - 1]) and (i == len(h) - 1
                                                                  or h[i] >= h[i + 1]):
            peak = i
            break
    if peak is None or edges[peak] > 0.25:
        return None
    j = peak + 1
    while j < len(h) - 1 and not (h[j] <= h[j - 1] and h[j] <= h[j + 1]):
        j += 1
    t = float(edges[j])
    low = small <= t
    frac = float(low.mean())
    if not 0.03 < frac < 0.9 or float(small[low].std()) > 0.06:
        return None
    return t


def anatomy_mask(disp, box, close: bool = True):
    """Boolean mask (full resolution) of the anatomy in the field, and whether a direct-exposure
    background was found. ``close=False``: without filling small holes and gaps (the air between
    fingers stays out)."""
    np = _np()
    top, bottom, left, right = box
    small = _downsample(disp[top:bottom, left:right], DOWN)
    t = background_threshold(small)
    background = t is not None
    low = small <= (t if background else -1)
    m = ~low if background else np.ones_like(low, dtype=bool)
    # a constant mid-grey is padding (a rotated image's corners), not anatomy; a constant black
    # or white is left in: it may be anatomy burned out or clipped by the window
    d = disp[top:bottom, left:right][:small.shape[0] * DOWN, :small.shape[1] * DOWN]
    var = _downsample(d.astype(np.float32) ** 2, DOWN) - small.astype(np.float32) ** 2
    m &= ~((var < 1e-7) & (small > 0.003) & (small < 0.997))
    if background:
        m = _shift_or(_erode(m, 1), 1)  # opening: specks of background noise
        if close:
            m = _erode(_shift_or(m, 2), 2)  # closing: small holes in the anatomy
    full = np.zeros(disp.shape, dtype=bool)
    up = np.repeat(np.repeat(m, DOWN, axis=0), DOWN, axis=1)
    hh, ww = bottom - top, right - left  # the last rows/columns the downsampling cut: edge copy
    up = np.pad(up, ((0, hh - up.shape[0]), (0, ww - up.shape[1])), mode="edge")
    full[top:bottom, left:right] = up
    return full, background


# ------------------------------------------------------------------------------ noise


def immerkaer_tiles(disp, mask, tile: int = TILE):
    """(sigma per tile, tile origins) for the tiles wholly inside ``mask``."""
    np = _np()
    h, w = disp.shape
    d = disp.astype(np.float32)
    conv = (d[:-2, :-2] - 2 * d[:-2, 1:-1] + d[:-2, 2:]
            - 2 * d[1:-1, :-2] + 4 * d[1:-1, 1:-1] - 2 * d[1:-1, 2:]
            + d[2:, :-2] - 2 * d[2:, 1:-1] + d[2:, 2:])
    a = np.abs(conv)
    sig, where = [], []
    k = math.sqrt(math.pi / 2) / 6
    for y in range(0, h - tile, tile):
        for x in range(0, w - tile, tile):
            if not mask[y:y + tile, x:x + tile].all():
                continue
            blk = a[y:y + tile - 2, x:x + tile - 2]
            sig.append(k * float(blk.mean()))
            where.append((y, x))
    return np.array(sig, dtype=np.float64), where


def haar_mad(disp, mask) -> float | None:
    np = _np()
    h, w = (disp.shape[0] // 2) * 2, (disp.shape[1] // 2) * 2
    d = disp[:h, :w]
    hh = (d[0::2, 0::2] - d[0::2, 1::2] - d[1::2, 0::2] + d[1::2, 1::2]) / 2
    m = mask[:h:2, :w:2] & mask[1:h:2, 1:w:2]
    if m.sum() < 1000:
        return None
    return float(np.median(np.abs(hh[m])) / 0.6745)


# ------------------------------------------------------------------------------ edges


def edges(disp, mask, box, spacing_mm: float, background: bool = False, avoid=None):
    """Edge width (10-90 %, mm), halo (overshoot / step) and width by direction, from profiles
    across the strongest gradients of the anatomy. ``avoid``: pixels no profile may start on."""
    np = _np()
    top, bottom, left, right = box
    d = disp
    gy = np.zeros_like(d)
    gx = np.zeros_like(d)
    gy[1:-1, :] = (d[2:, :] - d[:-2, :]) / 2
    gx[:, 1:-1] = (d[:, 2:] - d[:, :-2]) / 2
    g = np.hypot(gx, gy)
    margin = EDGE_HALF + 2
    inner = np.zeros_like(mask)
    inner[top + margin:bottom - margin, left + margin:right - margin] = True
    # inside the anatomy, not on the skin line: its edge against the background is where the
    # processing's enhancement and the dark halo show most, and it is not anatomy detail. A
    # profile is EDGE_HALF long, so the points keep that far and OUTLINE_MM more from the outline.
    r = math.ceil((EDGE_HALF + OUTLINE_MM / spacing_mm) / DOWN)
    sel = inner & (_coarse_erode(mask, r) if background else mask)
    if avoid is not None:
        sel &= ~avoid
    cand = g[sel]
    if cand.size < 100:
        return None
    thr = np.quantile(cand, 0.995)
    ys, xs = np.nonzero(sel & (g >= thr))
    if ys.size == 0:
        return None
    rng = np.random.default_rng(0)  # reproducible sampling
    if ys.size > MAX_EDGES:
        pick = rng.choice(ys.size, MAX_EDGES, replace=False)
        ys, xs = ys[pick], xs[pick]
    ny = gy[ys, xs] / g[ys, xs]
    nx = gx[ys, xs] / g[ys, xs]
    t = np.arange(-EDGE_HALF, EDGE_HALF + 1, dtype=np.float32)
    py = np.clip(np.rint(ys[:, None] + ny[:, None] * t[None, :]).astype(int), 0, d.shape[0] - 1)
    px = np.clip(np.rint(xs[:, None] + nx[:, None] * t[None, :]).astype(int), 0, d.shape[1] - 1)
    prof = d[py, px].astype(np.float64)  # rising along +t (the gradient direction)
    lo = np.median(prof[:, :4], axis=1)
    hi = np.median(prof[:, -4:], axis=1)
    step = hi - lo
    ok = step > 0.02
    if ok.sum() < 20:
        return None
    prof, lo, hi, step = prof[ok], lo[ok], hi[ok], step[ok]
    angle = np.degrees(np.arctan2(ny[ok], nx[ok])) % 180
    norm = (prof - lo[:, None]) / step[:, None]
    widths = []
    for row in norm:
        c = EDGE_HALF
        # the crossing points nearest the centre
        i10 = _crossing(row, 0.1, c, -1)
        i90 = _crossing(row, 0.9, c, +1)
        widths.append(i90 - i10 if i10 is not None and i90 is not None else np.nan)
    widths = np.array(widths)
    over = (np.maximum(prof.max(axis=1) - hi, 0) + np.maximum(lo - prof.min(axis=1), 0)) / \
        (2 * step)
    good = np.isfinite(widths)
    if good.sum() < 20:
        return None
    w_mm = widths[good] * spacing_mm
    halo = float(np.median(over[good]))
    if halo > HALO_MAX or float(np.median(widths[good])) < 1.0:
        # the enhancement's overshoot crosses 10 and 90 % within a pixel: no blur to read
        return {"edge_mm": None, "edge_p90_mm": None, "halo": halo, "edge_anisotropy": None,
                "edge_n": int(good.sum()), "edge_note": "processing",
                "edge_points": [[int(y), int(x)] for y, x in zip(ys[ok][good][:200],
                                                                xs[ok][good][:200], strict=False)]}
    by_dir = []
    for a0 in (0, 45, 90, 135):
        sel_d = good & (np.abs(((angle - a0 + 90) % 180) - 90) < 22.5)
        if sel_d.sum() >= 10:
            by_dir.append(float(np.median(widths[sel_d] * spacing_mm)))
    return {
        "edge_mm": float(np.median(w_mm)),
        "edge_p90_mm": float(np.quantile(w_mm, 0.9)),
        "halo": halo,
        "edge_anisotropy": (max(by_dir) / min(by_dir)) if len(by_dir) >= 2 and min(by_dir) > 0
        else None,
        "edge_n": int(good.sum()),
        "edge_points": [[int(y), int(x)] for y, x in zip(ys[ok][good][:200], xs[ok][good][:200],
                                                        strict=False)],
    }


def _crossing(row, level: float, c: int, direction: int):
    """Sub-pixel position where ``row`` crosses ``level``, searching from ``c`` outward."""
    n = len(row)
    i = c
    if direction < 0:
        while i > 0 and row[i] > level:
            i -= 1
        if i == 0 and row[0] > level:
            return None
        j = i + 1
    else:
        while i < n - 1 and row[i] < level:
            i += 1
        if i == n - 1 and row[-1] < level:
            return None
        j, i = i, i - 1
    a, b = row[i], row[j]
    return i + ((level - a) / (b - a) if b != a else 0.5)


# ---------------------------------------------------------------------------- measure


def spacing(ds) -> tuple[float, str]:
    """Pixel spacing in mm at the detector (or as calibrated) and where it came from."""
    for kw in ("PixelSpacing", "ImagerPixelSpacing"):
        v = ds.get(kw)
        if v is not None and len(v) >= 1:
            try:
                s = float(v[0])
            except (TypeError, ValueError):
                continue
            if s > 0:
                return s, kw
    raise NotMeasurable("no pixel spacing")


def lung_base(disp, mask, box) -> int | None:
    """The row (full resolution) where the lungs of a chest image end: the anatomy's dark class
    (Otsu) in the central half of each row (the flanks' soft tissue and a child's bowel gas lie
    outside it; rows less than 60 % anatomy there are skipped), smoothed, followed down from the
    row that holds the most until it falls under 5 %. None when it is not found, or ends in the
    upper half (a broad heart shadow hides the lungs there: no figure beats a wrong one)."""
    np = _np()
    top, bottom, left, right = box
    small = _downsample(disp[top:bottom, left:right], DOWN)
    m = mask[top:bottom, left:right][::DOWN, ::DOWN][:small.shape[0], :small.shape[1]]
    a = small[m]
    if a.size < 1000:
        return None
    low = (small <= otsu(a)) & m
    w = small.shape[1]
    c = slice(w // 4, 3 * w // 4)
    n = m[:, c].sum(axis=1)
    frac = np.where(n >= 0.6 * (c.stop - c.start), low[:, c].sum(axis=1) / np.maximum(n, 1), 0.0)
    frac = np.convolve(frac, np.ones(5) / 5, mode="same")
    i = int(np.argmax(frac))
    if frac[i] < 0.15:
        return None
    while i + 1 < frac.size and frac[i + 1] >= 0.05:
        i += 1
    if i < frac.size / 2:
        return None
    return top + (i + 1) * DOWN


def measure(ds, chest: bool = False) -> dict:
    """All measurements of one image (raises NotMeasurable with the reason). ``chest``: a chest
    exam, which adds the lung-level noise and the field below the lungs."""
    np = _np()
    raw, disp, stored_max = display(ds)
    sp, sp_src = spacing(ds)
    box = field_box(ds, disp)
    mask, background = anatomy_mask(disp, box)
    n_anat = int(mask.sum())
    if n_anat < 10000:
        raise NotMeasurable("anatomy too small to measure")
    top, bottom, left, right = box
    field_px = (bottom - top) * (right - left)

    # away from the skin line (its gradient is not noise)
    flat = (disp <= 0.003) | (disp >= 0.997)  # clipped by the window: no noise to see
    sig, tiles = immerkaer_tiles(disp, (_coarse_erode(mask, 2) if background else mask) & ~flat)
    noise, noise_tiles, noise_by_level, noise_lung = None, [], {}, None
    if sig.size >= 4:
        means = np.array([float(disp[y:y + TILE, x:x + TILE].mean()) for y, x in tiles])
        for lo in range(10):  # the noise curve by displayed level (the VOI LUT shapes it)
            s = (means >= lo / 10) & (means < (lo + 1) / 10)
            if s.sum() >= 3:
                noise_by_level[f"{lo / 10:.1f}"] = round(float(np.median(sig[s])), 5)
        mid = (means >= MID[0]) & (means <= MID[1])
        if mid.sum() >= 8:  # where the reader looks: the mid-grey of the display
            pick = mid
            noise = float(np.median(sig[mid]))
        else:  # little mid-grey: the most uniform fifth of the tiles
            pick = sig <= np.quantile(sig, 0.2)
            noise = float(np.mean(sig[pick]))
        noise_tiles = [list(map(int, t)) for t, keep in zip(tiles, pick, strict=False) if keep]
        lung = (means >= LUNG[0]) & (means < LUNG[1])
        if chest and lung.sum() >= 8:
            noise_lung = float(np.median(sig[lung]))
    mad = haar_mad(disp, mask)

    a = disp[mask]
    clip_raw = float(np.mean(raw[mask] >= stored_max))
    if background:  # without the gaps the closing filled (air between fingers), away from the edge
        open_mask = anatomy_mask(disp, box, close=False)[0]
        inside = _coarse_erode(open_mask, math.ceil(CLIP_INSIDE_MM / sp / DOWN)) & open_mask
    else:
        inside = mask
    b = disp[inside] if inside.sum() >= 1000 else a
    clip_disp_black = float(np.mean(b <= 0.003))
    clip_disp_white = float(np.mean(b >= 0.997))
    p2, p98 = (float(x) for x in np.quantile(a, [0.02, 0.98]))
    t2 = otsu(a[:: max(1, a.size // 200000)])
    lo_c, hi_c = a[a <= t2], a[a > t2]
    cnr = None
    if lo_c.size and hi_c.size and noise:
        cnr = float((hi_c.mean() - lo_c.mean()) / noise)

    # side markers and burned-in text are white (or black) on the display: no edge beside them
    avoid = _coarse_dilate(flat, math.ceil((EDGE_HALF + 2) / DOWN)) if flat.any() else None
    e = edges(disp, mask, box, sp, background, avoid) or {}

    below = None
    if chest:
        base = lung_base(disp, mask, box)
        below = round((bottom - base) * sp, 1) if base is not None else None

    ys = np.flatnonzero(mask[top:bottom, left:right].mean(axis=1) > 0.02)
    xs = np.flatnonzero(mask[top:bottom, left:right].mean(axis=0) > 0.02)
    if ys.size and xs.size:
        at, ab, al, ar = int(ys[0]), int(ys[-1]) + 1, int(xs[0]), int(xs[-1]) + 1
    else:
        at, ab, al, ar = 0, bottom - top, 0, right - left
    m_px = int(round(10 / sp))  # 1 cm margin
    kept = (min(ab + m_px, bottom - top) - max(at - m_px, 0)) * \
        (min(ar + m_px, right - left) - max(al - m_px, 0))
    unused = max(0.0, 1 - kept / field_px) if background else 0.0
    sub = mask[top:bottom, left:right]
    # read 1 cm inside the field: a thin bright strip along a detector or shutter edge is not
    # anatomy, and anatomy cut by the field still fills that line
    k = min(int(round(TOUCH_INSET_MM / sp)), sub.shape[0] // 4, sub.shape[1] // 4)
    touches = {"top": float(sub[k].mean()), "bottom": float(sub[-1 - k].mean()),
               "left": float(sub[:, k].mean()), "right": float(sub[:, -1 - k].mean())}
    cy, cx = (at + ab) / 2, (al + ar) / 2
    off = (float((cy - (bottom - top) / 2) / (bottom - top)),
           float((cx - (right - left) / 2) / (right - left)))

    return {
        "rows": int(disp.shape[0]), "cols": int(disp.shape[1]), "spacing_mm": sp,
        "spacing_src": sp_src, "field": [top, bottom, left, right],
        "field_mm": [round((bottom - top) * sp, 1), round((right - left) * sp, 1)],
        "anatomy_box": [top + at, top + ab, left + al, left + ar], "background": background,
        "anatomy_frac": round(n_anat / field_px, 4),
        "noise": noise, "noise_mad": mad, "noise_by_level": noise_by_level,
        "noise_lung": noise_lung, "chest": chest, "below_lungs_mm": below,
        # an even sample, so the preview shows where the median came from (the first ones in
        # row order would be only the top of the image)
        "noise_tiles": noise_tiles[::max(1, -(-len(noise_tiles) // MAX_TILES))],
        "noise_tiles_n": len(noise_tiles), "tile": TILE,
        "clip_raw": clip_raw, "clip_black": clip_disp_black, "clip_white": clip_disp_white,
        "range_used": p98 - p2, "p2": p2, "p98": p98, "cnr": cnr,
        "edge_mm": e.get("edge_mm"), "edge_p90_mm": e.get("edge_p90_mm"),
        "halo": e.get("halo"), "edge_anisotropy": e.get("edge_anisotropy"),
        "edge_n": e.get("edge_n"), "edge_points": e.get("edge_points", []),
        "edge_note": e.get("edge_note"),
        "unused_frac": unused, "touches": touches, "offset": off,
        "_disp": disp, "_mask": mask, "_raw_clip": (raw >= stored_max),
    }
