"""QR codes (ISO/IEC 18004) for the two-step sign-in setup: an authenticator app scans the
``otpauth://`` address instead of having its key typed.

Stdlib only, and only what that needs: byte mode, error correction level M, versions 1-10
(up to 213 bytes; an ``otpauth://`` address is about 120). The result is an SVG, which the
browser shows as an ``<img>`` from a ``data:`` address.
"""

from __future__ import annotations

from base64 import b64encode

# Level M, versions 1-10: (EC codewords per block, [(blocks, data codewords per block), ...])
_BLOCKS = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]),
    5: (24, [(2, 43)]), 6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)]),
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
          7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
_EC_M = 0  # the two format bits of level M

# GF(256) with the QR polynomial x^8 + x^4 + x^3 + x^2 + 1
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _ec(data: list[int], n: int) -> list[int]:
    """Reed-Solomon: the ``n`` error correction codewords of one block."""
    gen = [1]
    for i in range(n):  # (x - a^0)(x - a^1)...(x - a^(n-1)), highest power first
        gen = [a ^ _mul(b, _EXP[i]) for a, b in zip(gen + [0], [0] + gen, strict=True)]
    rem = [0] * n
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for j in range(n):
            rem[j] ^= _mul(gen[j + 1], factor)
    return rem


def _codewords(payload: bytes) -> tuple[int, list[int]]:
    """The smallest version that holds ``payload``, and its interleaved codewords."""
    for version, (_, groups) in _BLOCKS.items():
        capacity = sum(b * d for b, d in groups)
        count_bits = 8 if version < 10 else 16
        if 4 + count_bits + 8 * len(payload) <= capacity * 8:
            break
    else:
        raise ValueError(f"too long for a QR code here: {len(payload)} bytes (213 at most)")
    ec_len = _BLOCKS[version][0]
    bits = [0, 1, 0, 0]  # byte mode
    bits += [(len(payload) >> i) & 1 for i in range(count_bits - 1, -1, -1)]
    for byte in payload:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))  # terminator
    bits += [0] * (-len(bits) % 8)
    data = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(data) < capacity:
        data.append(pad)
        pad ^= 0xEC ^ 0x11
    blocks, at = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(data[at:at + size])
            at += size
    ecs = [_ec(b, ec_len) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out += [b[i] for b in blocks if i < len(b)]
    for i in range(ec_len):
        out += [e[i] for e in ecs]
    return version, out


def _penalty(m: list[list[bool]]) -> int:
    """The standard's mask score (lower is easier to read)."""
    size = len(m)
    score = 0
    lines = m + [[m[y][x] for y in range(size)] for x in range(size)]
    for line in lines:  # runs of five or more, and finder-like patterns
        run = 1
        for i in range(1, size + 1):
            if i < size and line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        s = "".join("1" if v else "0" for v in line)
        score += 40 * (s.count("10111010000") + s.count("00001011101"))
    for y in range(size - 1):  # 2x2 blocks of one colour
        for x in range(size - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, m))
    score += 10 * (abs(dark * 20 - size * size * 10) // (size * size))
    return score


_MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


def matrix(text: str, mask: int | None = None) -> list[list[bool]]:
    """The modules of the QR code of ``text`` (UTF-8), row by row; True is dark. No quiet zone.
    ``mask`` forces one of the eight masks (tests); by default the best scoring is used."""
    version, words = _codewords(text.encode("utf-8"))
    size = 17 + 4 * version
    m = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]  # function modules: never data, never masked

    def put(x: int, y: int, dark: bool) -> None:
        m[y][x] = dark
        fn[y][x] = True

    for i in range(size):  # timing
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # finders and their separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    pos = _ALIGN[version]
    for i, ay in enumerate(pos):
        for j, ax in enumerate(pos):
            if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                continue  # where the finders are
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
    if version >= 7:  # version information, twice
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = version << 12 | rem
        for i in range(18):
            dark = bool((bits >> i) & 1)
            a, b = size - 11 + i % 3, i // 3
            put(a, b, dark)
            put(b, a, dark)

    def draw_format(mask: int) -> None:
        data = _EC_M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        bit = [bool((bits >> i) & 1) for i in range(15)]
        for i in range(6):
            put(8, i, bit[i])
        put(8, 7, bit[6])
        put(8, 8, bit[7])
        put(7, 8, bit[8])
        for i in range(9, 15):
            put(14 - i, 8, bit[i])
        for i in range(8):
            put(size - 1 - i, 8, bit[i])
        for i in range(8, 15):
            put(8, size - 15 + i, bit[i])
        put(8, size - 8, True)  # the dark module

    draw_format(0)  # reserves the format areas before the data goes in
    bits = [(w >> i) & 1 for w in words for i in range(7, -1, -1)]
    k = 0
    right = size - 1
    while right >= 1:  # two-column zigzag from the bottom right; the remainder bits stay 0
        if right == 6:
            right = 5  # the vertical timing column
        upward = ((right + 1) & 2) == 0
        for vert in range(size):
            y = size - 1 - vert if upward else vert
            for x in (right, right - 1):
                if not fn[y][x]:
                    m[y][x] = bool(bits[k]) if k < len(bits) else False
                    k += 1
        right -= 2

    base = [row[:] for row in m]
    best = None
    for trial, rule in enumerate(_MASKS):
        if mask is not None and trial != mask:
            continue
        # in place: put() and draw_format() write to this same list
        m[:] = [[base[y][x] ^ (not fn[y][x] and rule(x, y)) for x in range(size)]
                for y in range(size)]
        draw_format(trial)
        score = _penalty(m)
        if best is None or score < best[0]:
            best = (score, [row[:] for row in m])
    return best[1]


def svg(text: str, quiet: int = 4) -> str:
    """An SVG of the QR code: one path of dark squares on white, ``quiet`` modules of margin."""
    mods = matrix(text)
    n = len(mods) + 2 * quiet
    path = "".join(f"M{x + quiet} {y + quiet}h1v1h-1z"
                   for y, row in enumerate(mods) for x, dark in enumerate(row) if dark)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" '
            f'shape-rendering="crispEdges"><rect width="{n}" height="{n}" fill="#fff"/>'
            f'<path fill="#000" d="{path}"/></svg>')


def data_uri(text: str) -> str:
    """The SVG as a ``data:`` address, for an ``<img src>`` (the CSP allows data: images)."""
    return "data:image/svg+xml;base64," + b64encode(svg(text).encode("ascii")).decode("ascii")
