"""The preview: the displayed image, reduced to about 512 pixels, with what was measured marked.

    green    the exposed field            cyan     the anatomy's extent
    yellow   the noise tiles used         magenta  the edges measured
    red      clipped pixels (burned out at the detector, or black/white on the display)

Written with the standard library (zlib): no imaging package.
"""

from __future__ import annotations

import struct
import zlib

SIZE = 512
COLORS = {"field": (40, 200, 60), "anatomy": (0, 200, 220), "noise": (240, 210, 0),
          "edge": (230, 0, 200), "clip": (230, 30, 30)}


def encode(rgb) -> bytes:
    """PNG bytes of an (h, w, 3) uint8 array."""
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + \
            struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def preview(m: dict) -> bytes:
    """The preview PNG from ``metrics.measure``'s result (it holds the arrays)."""
    import numpy as np

    disp, mask, raw_clip = m["_disp"], m["_mask"], m["_raw_clip"]
    h, w = disp.shape
    k = max(1, -(-max(h, w) // SIZE))  # ceil
    hh, ww = h // k, w // k
    small = disp[:hh * k, :ww * k].reshape(hh, k, ww, k).mean(axis=(1, 3))
    grey = (np.clip(small, 0, 1) * 255).astype(np.uint8)
    rgb = np.repeat(grey[:, :, None], 3, axis=2)
    clip = (raw_clip | (((disp <= 0.003) | (disp >= 0.997)) & mask))[:hh * k, :ww * k]
    clip = clip.reshape(hh, k, ww, k).mean(axis=(1, 3)) > 0.5
    rgb[clip] = (0.5 * rgb[clip] + 0.5 * np.array(COLORS["clip"])).astype(np.uint8)

    def rect(box, color, thick=1):
        t, b, lft, r = (int(v) // k for v in box)
        t, lft = max(t, 0), max(lft, 0)
        b, r = min(max(b - 1, t), hh - 1), min(max(r - 1, lft), ww - 1)
        for i in range(thick):
            rgb[min(t + i, hh - 1), lft:r + 1] = color
            rgb[max(b - i, 0), lft:r + 1] = color
            rgb[t:b + 1, min(lft + i, ww - 1)] = color
            rgb[t:b + 1, max(r - i, 0)] = color

    for y, x in m.get("noise_tiles", []):
        rect((y, y + m["tile"], x, x + m["tile"]), COLORS["noise"])
    for y, x in m.get("edge_points", []):
        yy, xx = min(y // k, hh - 1), min(x // k, ww - 1)
        rgb[max(yy - 1, 0):yy + 2, max(xx - 1, 0):xx + 2] = COLORS["edge"]
    rect(m["anatomy_box"], COLORS["anatomy"])
    rect(m["field"], COLORS["field"], 2)
    return encode(np.ascontiguousarray(rgb))
