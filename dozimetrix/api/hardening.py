"""Web hardening: security headers, a same-origin check for writes, request size caps,
an optional Host allowlist, a login throttle (counts in the database) and a cap on concurrent
password hashing.

Pure ASGI middleware, so streamed responses (/api/live, behind lighttpd with
stream-response-body = 2) pass through untouched.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from contextlib import contextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request

CSP = ("default-src 'self'; script-src 'self'; "
       # ECharts and a few components set style attributes; no inline scripts anywhere
       "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'")

SECURITY_HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
]
HSTS = (b"strict-transport-security", b"max-age=31536000")
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def _reject(status: int, message: str):
    body = json.dumps({"error": message}).encode()

    async def send_it(send):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
    return send_it


class HardeningMiddleware:
    def __init__(self, app, max_body: int, allowed_hosts: list[str] | None = None):
        self.app = app
        self.max_body = max_body
        self.allowed_hosts = {h.lower() for h in (allowed_hosts or []) if "*" not in h}

    def _same_origin(self, source: str, headers: dict) -> bool:
        """The page's origin is this server as the browser sees it: the Host header, or one of
        [web] allowed_hosts. X-Forwarded-Host is not read: any client can send it (the app
        cannot tell a proxy from a client here); a proxy that rewrites Host is configured
        through allowed_hosts instead."""
        netloc = urlsplit(source).netloc.lower()
        if not netloc:
            return False
        return netloc == headers.get("host", "").lower() or \
            netloc.split(":")[0] in self.allowed_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        path, method = scope.get("path", ""), scope.get("method", "GET")

        if method in UNSAFE and path.startswith("/api/"):
            # a browser always sends Origin on cross-origin writes: it must be this host
            source = headers.get("origin") or headers.get("referer")
            if source and not self._same_origin(source, headers):
                return await _reject(403, "cross-origin request refused")(send)

        if path.startswith("/api/"):
            length = headers.get("content-length")
            if length and length.isdigit() and int(length) > self.max_body:
                return await _reject(413, "request body too large")(send)
            seen = 0
            inner_receive = receive

            async def receive():
                nonlocal seen
                message = await inner_receive()
                if message["type"] == "http.request":
                    seen += len(message.get("body", b""))
                    if seen > self.max_body:
                        raise HTTPException(413, "request body too large")
                return message

        https = scope.get("scheme") == "https"

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message.get("headers", [])}
                extra = [h for h in SECURITY_HEADERS if h[0] not in have]
                if https and HSTS[0] not in have:
                    extra.append(HSTS)
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        return await self.app(scope, receive, send_with_headers)


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def web_warnings(settings, host: str | None = None) -> list[str]:
    """What in [web] / [security] weakens the sign-in protections (`serve` and `info` print
    these; docs/deploy.md, Reverse proxy, says why)."""
    host = host or settings.web_host
    out = []
    wide = [p for p in settings.web_trusted_proxies if "/" in p or "*" in p]
    if wide:
        out.append(f"[web] trusted_proxies has a range ({', '.join(wide)}): any client there "
                   "can set its own address, past the sign-in throttle; list single addresses")
    if host not in LOOPBACK:
        out.append(f"listening on {host}; put Dozimetrix behind an HTTPS reverse proxy")
        if not settings.secure_cookies:
            out.append("[security] secure_cookies is off; set it to true behind HTTPS")
        if not settings.web_allowed_hosts:
            out.append("[web] allowed_hosts is empty: any Host header is answered; list the "
                       "names users type")
    return out


def install_hardening(app: FastAPI, settings) -> None:
    app.add_middleware(HardeningMiddleware, max_body=int(settings.max_upload_mb * 1024 * 1024),
                       allowed_hosts=list(settings.web_allowed_hosts))
    if settings.web_allowed_hosts:
        from starlette.middleware.trustedhost import TrustedHostMiddleware

        app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.web_allowed_hosts))


class MemoryFailures:
    """Failure times per key, in this process (tests; a server without a database)."""

    def __init__(self):
        self._fails: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, since: float) -> deque:
        q = self._fails.setdefault(key, deque())
        while q and q[0] <= since:
            q.popleft()
        return q

    def recent(self, keys: list[str], since: float, session=None) -> dict[str, list[float]]:
        with self._lock:
            out = {k: list(self._recent(k, since)) for k in keys}
            if len(self._fails) > 10000:  # drop idle keys
                for k in [k for k, q in self._fails.items() if not self._recent(k, since)]:
                    del self._fails[k]
            return out

    def add(self, keys: list[str], now: float, session=None) -> None:
        with self._lock:
            for k in keys:
                self._fails.setdefault(k, deque()).append(now)

    def forget(self, key: str, session=None) -> None:
        with self._lock:
            self._fails.pop(key, None)


class DbFailures:
    """Failure times in the ``login_failure`` table: a restart does not reset them, and more
    than one worker would share them. Keys are HMACs, so no address or name is stored.

    Each call takes the request's database session: a second one would wait for the request's
    own write lock (SQLite transactions begin IMMEDIATE). Writes are committed with the request
    (its audit row); without a session, the store opens and commits its own.
    """

    def __init__(self, maker, secret: bytes):
        self.maker = maker
        self.secret = secret

    def _h(self, key: str) -> str:
        import hashlib
        import hmac

        return hmac.new(self.secret, b"throttle:" + key.encode(), hashlib.sha256).hexdigest()[:32]

    @contextmanager
    def _session(self, session):
        if session is not None:
            yield session
            session.flush()
            return
        with self.maker() as own:
            yield own
            own.commit()

    def recent(self, keys: list[str], since: float, session=None) -> dict[str, list[float]]:
        from sqlalchemy import select

        from ..db.models import LoginFailure

        hashed = {self._h(k): k for k in keys}
        out: dict[str, list[float]] = {k: [] for k in keys}
        with self._session(session) as s:
            for key, at in s.execute(
                    select(LoginFailure.key, LoginFailure.at)
                    .where(LoginFailure.key.in_(list(hashed)), LoginFailure.at > since)
                    .order_by(LoginFailure.at)):
                out[hashed[key]].append(at)
        return out

    def add(self, keys: list[str], now: float, session=None) -> None:
        from ..db.models import LoginFailure

        with self._session(session) as s:
            s.add_all([LoginFailure(key=self._h(k), at=now) for k in keys])

    def forget(self, key: str, session=None) -> None:
        from sqlalchemy import delete

        from ..db.models import LoginFailure

        with self._session(session) as s:
            s.execute(delete(LoginFailure).where(LoginFailure.key == self._h(key)))


def prune_failures(session, window_s: float = 900.0, now: float | None = None) -> int:
    """Delete counted failures older than twice the window (run by `maintain`)."""
    from sqlalchemy import delete

    from ..db.models import LoginFailure

    cut = (now or time.time()) - 2 * window_s
    return session.execute(delete(LoginFailure).where(LoginFailure.at < cut)).rowcount or 0


def prune_revoked(session, now: float | None = None) -> int:
    """Delete signed-out tokens that have expired anyway (run by `maintain`)."""
    from sqlalchemy import delete

    from ..db.models import RevokedSession

    cut = now or time.time()
    return session.execute(delete(RevokedSession).where(RevokedSession.exp < cut)).rowcount or 0


class LoginThrottle:
    """Failed attempts per client address and per username in a sliding window.

    The counts live in ``store``: the database (``DbFailures``) in the web service, so a
    restart does not reset them; in memory (``MemoryFailures``) by default.
    """

    def __init__(self, max_failures: int = 5, window_s: float = 900.0,
                 max_per_ip: int = 20, clock=None, store=None):
        self.max_failures = max_failures
        self.max_per_ip = max_per_ip
        self.window_s = window_s
        self.store = store or MemoryFailures()
        # the database keeps wall-clock times (they outlive the process)
        self.clock = clock or (time.time if store is not None else time.monotonic)

    def _keys(self, request: Request, kind: str, username: str | None):
        ip = request.client.host if request.client else "?"
        keys = [(f"{kind}:ip:{ip}", self.max_per_ip)]
        if username is not None:
            user = username.strip().lower()[:150]
            # per address and name: a stranger cannot lock the real user out from elsewhere;
            # the name alone only stops a wide distributed guess (ten times the limit)
            keys.append((f"{kind}:pair:{ip}:{user}", self.max_failures))
            keys.append((f"{kind}:user:{user}", self.max_failures * 10))
        return keys

    def check(self, request: Request, kind: str, username: str | None = None,
              session=None) -> None:
        now = self.clock()
        keys = self._keys(request, kind, username)
        recent = self.store.recent([k for k, _ in keys], now - self.window_s, session)
        for key, limit in keys:
            times = recent[key]
            if len(times) >= limit:
                wait = int(times[-limit] + self.window_s - now) + 1
                raise HTTPException(429, "too many failed attempts, try again later",
                                    headers={"Retry-After": str(max(wait, 1))})

    def fail(self, request: Request, kind: str, username: str | None = None,
             session=None) -> bool:
        """Count a failure; True when it locks an address or a name (every name from that
        address, or that name from every address): the caller writes one audit row, which the
        brute-force watch reads. A user's own address and name reaching its limit (a forgotten
        password) is refused too, but is not that signal."""
        now = self.clock()
        keys = self._keys(request, kind, username)
        self.store.add([k for k, _ in keys], now, session)
        recent = self.store.recent([k for k, _ in keys], now - self.window_s, session)
        return any(len(recent[k]) == limit for k, limit in keys if ":pair:" not in k)

    def clear(self, request: Request, kind: str, username: str | None = None,
              session=None) -> None:
        for key, _ in self._keys(request, kind, username)[1:2]:  # the pair; keep the others
            self.store.forget(key, session)


class ScryptSlots:
    """At most ``n`` password checks (scrypt: 16 MB and ~50 ms each) at the same time.

    The throttle limits each address and each name; this limits the whole server, so a flood
    from many addresses cannot take all the memory and the worker threads. There is no
    site-wide failure count: one would let a stranger lock every user out.
    """

    def __init__(self, n: int = 4, wait_s: float = 0.25):
        self._sem = threading.BoundedSemaphore(n)
        self.wait_s = wait_s

    @contextmanager
    def slot(self):
        if not self._sem.acquire(timeout=self.wait_s):
            raise HTTPException(503, "the server is busy, try again",
                                headers={"Retry-After": "2"})
        try:
            yield
        finally:
            self._sem.release()
