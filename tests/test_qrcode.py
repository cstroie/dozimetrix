"""QR codes for the two-step setup: the error correction, the format bits, the size of each
version, and (where OpenCV is installed) a real decoder reading them back."""

import base64
import random
import string

import pytest

from dozimetrix import qrcode as qr


def _syndromes_zero(block: list[int], ec_len: int) -> bool:
    """A Reed-Solomon codeword evaluates to 0 at a^0 .. a^(ec_len-1)."""
    for i in range(ec_len):
        acc = 0
        for byte in block:
            acc = qr._mul(acc, qr._EXP[i]) ^ byte
        if acc:
            return False
    return True


@pytest.mark.parametrize("length", [1, 14, 26, 42, 62, 84, 106, 122, 154, 180, 213])
def test_error_correction_of_every_block(length):
    version, words = qr._codewords(b"x" * length)
    ec_len, groups = qr._BLOCKS[version]
    sizes = [d for count, d in groups for _ in range(count)]
    data_total = sum(sizes)
    blocks = [[] for _ in sizes]
    for i in range(max(sizes)):  # undo the interleaving
        for b, size in enumerate(sizes):
            if i < size:
                blocks[b].append(words.pop(0))
    assert len(words) == ec_len * len(sizes)
    for _ in range(ec_len):
        for b in range(len(sizes)):
            blocks[b].append(words.pop(0))
    assert all(_syndromes_zero(b, ec_len) for b in blocks)
    assert data_total == sum(d * c for c, d in groups)


def test_smallest_version_and_limits():
    assert len(qr.matrix("a")) == 21  # version 1
    assert len(qr.matrix("a" * 14)) == 21 and len(qr.matrix("a" * 15)) == 25  # 14 bytes fit M1
    assert len(qr.matrix("a" * 213)) == 57  # version 10
    with pytest.raises(ValueError):
        qr.matrix("a" * 214)


def test_format_bits_name_level_m_and_the_mask():
    for mask in range(8):
        m = qr.matrix("otpauth://totp/x", mask)
        size = len(m)
        first = [m[0][8], m[1][8], m[2][8], m[3][8], m[4][8], m[5][8], m[7][8], m[8][8], m[8][7]]
        first += [m[8][14 - i] for i in range(9, 15)]
        second = [m[8][size - 1 - i] for i in range(8)]
        second += [m[size - 15 + i][8] for i in range(8, 15)]
        bits = sum(b << i for i, b in enumerate(first))
        other = sum(b << i for i, b in enumerate(second))
        value = bits ^ 0x5412
        assert value >> 13 == 0 and (value >> 10) & 7 == mask  # level M is 00
        assert other == bits


def test_svg_and_data_uri():
    s = qr.svg("a")
    assert s.startswith("<svg") and 'viewBox="0 0 29 29"' in s  # 21 + 2 * 4 quiet modules
    uri = qr.data_uri("a")
    assert base64.b64decode(uri.split(",", 1)[1]).decode() == s


def test_a_real_decoder_reads_them():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    detectors = [cv2.QRCodeDetector()]
    if hasattr(cv2, "QRCodeDetectorAruco"):
        detectors.append(cv2.QRCodeDetectorAruco())

    def read(m):
        a = np.pad(np.array(m, dtype=np.uint8), 4)
        for scale in (6, 8, 10):  # OpenCV misses the odd synthetic code at one scale
            img = np.where(np.kron(a, np.ones((scale, scale), dtype=np.uint8)) == 1, 0, 255)
            for d in detectors:
                got = d.detectAndDecode(img.astype(np.uint8))[0]
                if got:
                    return got
        return ""

    rng = random.Random(7)
    texts = ["otpauth://totp/Dozimetrix:ana?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer="
             "Dozimetrix&algorithm=SHA1&digits=6&period=30", "Ștefan"]
    texts += ["".join(rng.choice(string.ascii_letters + ":/?=&") for _ in range(n))
              for n in (5, 27, 60, 100, 140, 182, 213)]
    for text in texts:
        assert read(qr.matrix(text)) == text
        for mask in range(8):
            assert read(qr.matrix(text, mask)) == text
