"""Time-based one-time passwords (RFC 6238, the 6-digit, 30-second, SHA-1 kind every
authenticator app reads), and single-use recovery codes.

Stdlib only. The shared secret is kept sealed in the database (``secretbox``); recovery codes
are kept as scrypt hashes, like passwords.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

STEP = 30
DIGITS = 6
WINDOW = 1  # one step either side: a phone clock 30 s off still works
RECOVERY_CODES = 8


def new_secret() -> str:
    """160 random bits, base32 without padding (what the apps expect to be typed)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret: str, step: int, digits: int = DIGITS, digest=hashlib.sha1) -> str:
    """The HOTP value (RFC 4226) for one counter value."""
    mac = hmac.new(_key(secret), struct.pack(">Q", step), digest).digest()
    off = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** digits).zfill(digits)


def step_of(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP)


def verify(secret: str, code: str, last_step: int | None = None,
           now: float | None = None, window: int = WINDOW) -> int | None:
    """The time step the code belongs to, or None. A step at or before ``last_step`` (the one
    used last) is refused, so a code seen over a shoulder cannot be used a second time."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    here = step_of(now)
    for step in range(here - window, here + window + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def uri(secret: str, account: str, issuer: str = "Dozimetrix") -> str:
    """The otpauth:// address an authenticator app takes (typed, pasted or as a QR code)."""
    label = quote(f"{issuer}:{account}", safe=":@")
    query = urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1",
                       "digits": DIGITS, "period": STEP})
    return f"otpauth://totp/{label}?{query}"


def new_recovery_codes(n: int = RECOVERY_CODES) -> list[str]:
    """``xxxxx-xxxxx`` codes (lower-case base32, no look-alike confusion in a 10-char code)."""
    out = []
    for _ in range(n):
        raw = base64.b32encode(secrets.token_bytes(7)).decode("ascii").lower()[:10]
        out.append(f"{raw[:5]}-{raw[5:]}")
    return out


def normalise_recovery(code: str) -> str:
    c = "".join(ch for ch in (code or "").lower() if ch.isalnum())
    return f"{c[:5]}-{c[5:]}" if len(c) == 10 else ""


def looks_like_recovery(code: str) -> bool:
    return bool(normalise_recovery(code))
