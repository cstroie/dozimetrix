"""FastAPI application: serves the static UI and the JSON API.

Privacy rules:
* every /api route except /api/login requires a session;
* responses carry patient pseudonyms only; identifiers need the `pid` role and an explicit,
  audit-logged call (POST /api/studies/{id}/identify);
* the server is meant to bind to localhost or sit behind an HTTPS reverse proxy, and the
  access log is disabled by `dozimetrix serve` because query strings may contain identifiers.
"""

from __future__ import annotations

import datetime as dt
import html as _html
import json
import re
import secrets
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .. import devices as device_registry
from .. import query as querylang
from ..config import Settings, load_settings
from ..db.models import AuditLog, RevokedSession, Study, User
from ..db.session import make_engine, make_sessionmaker
from ..security import (
    hash_password,
    load_or_create_secret,
    login_name_tag,
    read_session_token,
    read_token,
    session_stamp,
    sign_session,
    sign_token,
    verify_password,
)
from . import admin, data
from .hardening import DbFailures, LoginThrottle, ScryptSlots, install_hardening

WEB = Path(__file__).resolve().parent.parent / "web"
LOGIN_HTML = Path(__file__).resolve().parent / "login.html"
SETUP_HTML = Path(__file__).resolve().parent / "setup.html"
COOKIE = "dt_session"
MFA_COOKIE = "dt_mfa"  # between the password and the second factor: 5 minutes, nothing else
MFA_SECONDS = 300
TRUST_COOKIE = "dt_trust"  # a browser that skips the code step (routes/mfa.py)
# what a user whose roles need a second factor, and who has none yet, may still reach
MFA_ENROL_PATHS = frozenset({"/api/me", "/api/me/totp/setup", "/api/me/totp/confirm",
                             "/api/logout", "/api/logout/all"})
PAGES = {"": "index.html", "index.html": "index.html", "studies.html": "studies.html",
         "study.html": "study.html", "charts.html": "charts.html",
         "devices.html": "devices.html", "drl.html": "drl.html", "drl-sets.html": "drl-sets.html",
         "review.html": "review.html",
         "reports.html": "reports.html", "quality.html": "quality.html",
         "rules.html": "rules.html", "integration.html": "integration.html",
         "users.html": "users.html", "audit.html": "audit.html",
         "alerts.html": "alerts.html", "local-drl.html": "local-drl.html",
         "protocols.html": "protocols.html",
         "indications.html": "indications.html", "survey-central.html": "survey-central.html",
         "dose-statement.html": "dose-statement.html", "settings.html": "settings.html",
         "maintenance.html": "maintenance.html",
         "analysis.html": "analysis.html", "followups.html": "followups.html",
         "incidents.html": "incidents.html", "qa.html": "qa.html",
         "digests.html": "digests.html", "kfactors.html": "kfactors.html",
         "regulations.html": "regulations.html", "mapping-audit.html": "mapping-audit.html",
         "indication-codes.html": "indication-codes.html", "indication-audit.html": "indication-audit.html",
         "grading.html": "grading.html"}
OLD_PAGES = {"dicom.html": "integration.html"}


_HOST_IPS_TTL_S = 60.0
_host_ips_seen: tuple[float, list[str]] | None = None


def _host_ips() -> list[str]:
    """This machine's IPv4 addresses (what modalities and PACS must be told to send to). Asking the
    resolver for the host name can take seconds when DNS is slow, and the Integration page asks on
    every refresh, so the answer is kept for a minute."""
    global _host_ips_seen
    import time

    if _host_ips_seen and time.monotonic() - _host_ips_seen[0] < _HOST_IPS_TTL_S:
        return list(_host_ips_seen[1])
    ips = _lookup_host_ips()
    _host_ips_seen = (time.monotonic(), ips)
    return list(ips)


def _lookup_host_ips() -> list[str]:
    import socket

    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:  # the address of the default route, no packet is sent
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            ips.add(sk.getsockname()[0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


class RevalidatedStatic(StaticFiles):
    """Static files that the browser must revalidate (ETag / 304) on every load: without a
    Cache-Control header it caches scripts heuristically and keeps showing an old page after
    an update."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


# bounds on what reaches scrypt: a sign-in, a password change or the setup PIN can never carry
# megabytes (the body cap is for uploads); usernames are 1-64 characters, older ones at most 150
NAME_MAX, PASSWORD_MAX = 150, 1024


class LoginIn(BaseModel):
    username: str = Field(max_length=NAME_MAX)
    password: str = Field(max_length=PASSWORD_MAX)


class LocalDRLIn(BaseModel):
    name: str
    grid: str = ""  # "": national where the country pack has national groups, else icrp
    start: dt.date
    end: dt.date
    min_n: int = 10
    rule: str = "pooled"
    p75_n: int = 30
    q: str = "origin:local"
    estimated: bool = False
    rows: list[dict]


class ActionIn(BaseModel):
    year: int | None = None
    quarter: int | None = None
    finding: str | None = None
    action: str | None = None
    owner: str | None = None
    status: str | None = None  # open | doing | done


class GlandularityIn(BaseModel):
    percent: float | None = None  # 0..100, None removes it


class PhantomIn(BaseModel):
    phantom: bool | None  # True / False for this study; None follows the patient's flag


class IndicationIn(BaseModel):
    code: str | None = None


class IndicationMapIn(BaseModel):
    text: str
    code: str | None = None


class InstitutionNameIn(BaseModel):
    name: str | None = None


class PasswordIn(BaseModel):
    current: str = Field(max_length=PASSWORD_MAX)
    new: str = Field(max_length=PASSWORD_MAX)


class TokenIn(BaseModel):
    token: str = Field(max_length=200)


class SetupAdminIn(BaseModel):
    token: str = Field(max_length=200)
    username: str = Field(max_length=NAME_MAX)
    password: str = Field(max_length=PASSWORD_MAX)
    name: str | None = Field(default=None, max_length=255)


class JobIn(BaseModel):
    """Start a maintenance job: ``days`` limits it to the last N days, none = every study."""
    days: int | None = Field(default=None, ge=1, le=3650)


class SiteIn(BaseModel):
    name: str
    code: str | None = None
    pack: str | None = None  # the country pack (pack.py); None keeps the current one
    population: str | None = None  # paediatric / mixed / adult (population.py)


class DevicePatch(BaseModel):
    display_name: str | None = None
    modality_override: str | None = None
    origin: str | None = None
    his_policy: str | None = None
    decommissioned: bool | None = None
    decommissioned_on: str | None = None
    image_quality: bool | None = None


class MergeIn(BaseModel):
    record_ids: list[int]
    survivor_id: int
    display_name: str | None = None


class DismissIn(BaseModel):
    record_ids: list[int]


class UserIn(BaseModel):
    username: str | None = None
    name: str | None = None
    roles: list[str] | None = None
    active: bool | None = None
    password: str | None = Field(default=None, max_length=PASSWORD_MAX)


class NodeIn(BaseModel):
    name: str | None = None
    aet: str | None = None
    host: str | None = None
    port: int | None = None
    enabled: bool | None = None
    query_retrieve: bool | None = None
    sends: bool | None = None
    retrieve: str | None = None
    move_destination: str | None = None
    modalities: str | None = None
    max_results: int | None = None
    timeout: int | None = None
    sync_days: int | None = None
    notes: str | None = None


class HisServerIn(BaseModel):
    name: str | None = None
    kind: str | None = None
    base_url: str | None = None
    username: str | None = None
    password: str | None = None  # write-only; "" clears it
    enabled: bool | None = None
    timeout: int | None = None
    modalities: str | None = None
    min_interval_s: float | None = None
    backfill_hours: str | None = None
    notes: str | None = None


class AckIn(BaseModel):
    note: str | None = None


class QAIn(BaseModel):
    kind: str
    done_on: dt.date
    next_due: dt.date | None = None
    factor: float | None = None
    result: str | None = Field(None, max_length=255)
    note: str | None = Field(None, max_length=1024)


class IncidentIn(BaseModel):
    alert_id: int | None = None
    study_id: int | None = None
    title: str | None = Field(None, max_length=255)


class IncidentPatch(BaseModel):
    title: str | None = Field(None, max_length=255)
    cause: str | None = None
    actions: str | None = None
    outcome: str | None = None
    reportable: bool | None = None
    reportable_basis: str | None = Field(None, max_length=1024)
    reported_at: dt.datetime | None = None
    report_reference: str | None = Field(None, max_length=128)
    note: str | None = None  # appended to the log
    action: str | None = None  # close | reopen (the reason is in note)


class FollowupIn(BaseModel):
    status: str | None = None
    outcome: str | None = Field(None, max_length=255)
    note: str | None = Field(None, max_length=1024)
    check_due: dt.date | None = None


class AckManyIn(BaseModel):
    ids: list[int]
    note: str | None = None


class RulePatch(BaseModel):
    enabled: bool | None = None
    threshold: float | None = None
    severity: str | None = None
    notify: bool | None = None
    window_days: int | None = None
    max_age_days: int | None = None
    name: str | None = None


class RuleIn(BaseModel):
    """A new alert rule (the kinds that need no extra settings; device rules are seeded)."""
    name: str
    kind: str
    metric: str | None = None
    modality: str | None = None
    threshold: float | None = None  # in the metric's stored unit (Gy, Gy.cm2, ...)
    window_days: int | None = None
    max_age_days: int | None = None
    region: str | None = None  # a CT body region: head, neck, chest, ...
    severity: str = "warn"
    notify: bool = False
    note: str | None = None


class SettingsIn(BaseModel):
    """Site-wide settings (Admin → Settings): all optional, a partial update."""
    name: str | None = None  # the site name and code are the first-run wizard's
    code: str | None = None
    base_url: str | None = None  # "" = back to the toml's [notify] base_url
    spool_retention_days: int | None = None  # null = back to the toml's value
    identifier_retention_years: int | None = None  # 0 / null = off
    alert_colors: dict[str, str | None] | None = None  # category -> #rrggbb; empty = default


class PackIn(BaseModel):
    """Admin → Settings: the population examined (the country pack is fixed at install)."""
    population: str | None = None


class NotifyIn(BaseModel):
    """Notification settings an admin sets in the UI (all optional: a partial update). An empty
    list/string clears a field back to the toml value; the two secrets are write-only."""
    email_to: list[str] | None = None
    email_from: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_starttls: bool | None = None
    smtp_ssl: bool | None = None
    smtp_user: str | None = None
    ntfy_url: str | None = None
    smtp_password: str | None = None  # "" = unchanged
    ntfy_token: str | None = None
    clear_smtp_password: bool = False
    clear_ntfy_token: bool = False


class NotifyTestIn(BaseModel):
    channel: str


RULE_KINDS = ("threshold", "cumulative", "count", "repeat_exam", "drl_ratio", "pregnant")


class DecisionIn(BaseModel):
    family: str  # rx | rf | ct
    field: str  # protocol | anatomy | study_description | procedure_name | ...
    text: str
    code: str | None = None  # nomenclator code; null clears the decision


def create_app(settings: Settings | None = None, engine: Engine | None = None,
               secret: bytes | None = None, now: dt.datetime | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = engine or make_engine(settings.database_url)
    maker = make_sessionmaker(engine)
    secret = secret or load_or_create_secret(settings.secret_file)
    app = FastAPI(title="Dozimetrix", docs_url="/api/docs", redoc_url="/api/redoc", openapi_url="/api/openapi.json")
    # Compress text responses for slow links (ECharts: 1 MB -> 330 KB); Starlette leaves the live
    # event stream (text/event-stream) uncompressed, so events are not held back in a buffer.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.state.secret = secret
    app.state.settings = settings
    app.state.fixed_now = now  # tests only
    from ..specs import plugins as _plugins

    app.state.plugins = _plugins.load(settings.plugins_dir)  # trusted code, see specs/plugins.py
    if app.state.plugins:
        with maker() as s0:
            for pl in app.state.plugins:
                s0.add(AuditLog(username="system", action="plugin", target=pl["file"],
                                detail={"sha256": pl["sha256"], "error": pl["error"]}))
            s0.commit()

    def db() -> Iterator[Session]:
        with maker() as session:
            yield session

    install_hardening(app, settings)
    app.state.live_streams = {}
    from .resultcache import ResultCache

    app.state.result_cache = rc = ResultCache(settings.result_cache_s)
    throttle = LoginThrottle(store=DbFailures(maker, secret))  # survives a restart
    # the setup PIN is tried before the schema exists: its counts stay in memory (a restart
    # issues a new PIN anyway)
    setup_throttle = LoginThrottle()
    app.state.login_throttle = throttle
    scrypt_slots = app.state.scrypt_slots = ScryptSlots()

    def _stamp(user: User) -> str:
        return session_stamp(secret, user.password_hash, user.roles or "",
                             user.session_epoch or 0)

    def session_user(request: Request, session: Session) -> User | None:
        """The active user a valid cookie names, if its password and roles are unchanged and
        this token was not signed out."""
        token = read_session_token(secret, request.cookies.get(COOKIE))
        if not token:
            return None
        user = session.get(User, token["uid"])
        if user is None or not user.is_active:
            return None
        if token["s"] != _stamp(user):
            return None
        if session.get(RevokedSession, (user.id, token["n"])) is not None:
            return None
        return user

    def set_session_cookie(request: Request, response: Response, user: User) -> None:
        response.set_cookie(
            COOKIE, sign_session(secret, user.id, settings.session_hours,
                                 stamp=_stamp(user)),
            httponly=True, samesite="strict",
            # always Secure over HTTPS (X-Forwarded-Proto from a trusted proxy)
            secure=settings.secure_cookies or request.url.scheme == "https",
            max_age=int(settings.session_hours * 3600), path="/")

    def mfa_required(user: User) -> bool:
        return bool(set(settings.mfa_required_roles) & user.role_set())

    def mfa_state(user: User) -> dict:
        enrolled = bool(user.totp_secret)
        required = mfa_required(user)
        return {"enrolled": enrolled, "required": required, "enrol_now": required and not enrolled,
                "recovery_left": len(user.recovery_hashes or []) if enrolled else None}

    def current_user(request: Request, session: Session = Depends(db)) -> User:
        user = session_user(request, session)
        if user is None:
            raise HTTPException(401, "login required")
        if (not user.totp_secret and mfa_required(user)
                and request.url.path not in MFA_ENROL_PATHS):
            raise HTTPException(403, "second factor required")
        return user

    def admin_only(user: User) -> None:
        if "admin" not in user.role_set():
            raise HTTPException(403, "the admin role is required")

    def admin_user(user: User = Depends(current_user)) -> User:
        if "admin" not in user.role_set():
            raise HTTPException(403, "the admin role is required")
        return user

    def reports_user(user: User = Depends(current_user)) -> User:
        """The pages under Reports and Quality (analyses, registers): the exporter or the admin
        role, the same rule as for downloading reports; writes stay admin only."""
        if not user.role_set() & {"exporter", "admin"}:
            raise HTTPException(403, "the exporter role is required")
        return user

    def admin_write(session: Session, request: Request, user: User, action: str,
                    target: str, fn):
        try:
            result = fn()
        except admin.AdminError as e:
            session.rollback()
            raise HTTPException(400, str(e)) from e
        _audit(session, request, user, action, target, result)
        session.commit()
        return result

    def clock() -> dt.datetime:
        return app.state.fixed_now or dt.datetime.now()

    # ------------------------------------------------------------------ first-run setup

    from .. import setup as first_run

    app.state.setup_token = None
    app.state.setup_fails = 0

    def setup_token(session: Session) -> str | None:
        """The one-time token while no account exists (issued at start, or lazily)."""
        if not first_run.needs_admin(session):
            return None
        if app.state.setup_token is None:
            app.state.setup_token = first_run.issue_token(settings.data_dir)
        return app.state.setup_token

    with maker() as _s:
        setup_token(_s)

    def optional_user(request: Request, session: Session) -> User | None:
        return session_user(request, session)

    def setup_guard(request: Request, session: Session) -> User | None:
        """No account yet: open (the token protects the first write). Else: admin only."""
        if first_run.needs_admin(session):
            return None
        user = optional_user(request, session)
        if user is None:
            raise HTTPException(401, "login required")
        if "admin" not in user.role_set():
            raise HTTPException(403, "the admin role is required")
        return user

    def _token_ok(request: Request, session: Session, token: str) -> None:
        try:
            first_run.check_token(setup_token(session), token)
        except first_run.SetupError:
            setup_throttle.fail(request, "setup")
            app.state.setup_fails += 1
            if app.state.setup_fails >= first_run.MAX_TOKEN_FAILS:  # a PIN is guessable: rotate
                app.state.setup_fails = 0
                app.state.setup_token = first_run.issue_token(settings.data_dir)
            raise

    def _setup(fn):
        try:
            return fn()
        except first_run.SetupError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/setup/status")
    def setup_status(request: Request, session: Session = Depends(db)):
        setup_guard(request, session)
        return first_run.status(session, settings)

    @app.post("/api/setup/database")
    def setup_database(body: TokenIn, request: Request,
                       session: Session = Depends(db)):
        """Fresh install only (no account yet; token): create the schema, load seeds."""
        setup_throttle.check(request, "setup")
        _setup(lambda: _token_ok(request, session, body.token))
        report = first_run.prepare_database(session, settings)
        session.commit()
        return {"report": report}

    @app.post("/api/setup/admin")
    def setup_admin(body: SetupAdminIn, request: Request, response: Response,
                    session: Session = Depends(db)):
        setup_throttle.check(request, "setup")
        if not first_run.needs_admin(session):  # not a token problem: say what it is
            raise HTTPException(409, "an account already exists: sign in at /login")
        _setup(lambda: _token_ok(request, session, body.token))
        with scrypt_slots.slot():
            user = _setup(lambda: first_run.create_admin(session, body.model_dump()))
        _audit(session, request, user, "setup.admin", user.username)
        session.commit()
        app.state.setup_token = None
        set_session_cookie(request, response, user)
        return _me(user)

    @app.post("/api/setup/site")
    def setup_site(body: SiteIn, request: Request, user: User = Depends(admin_user),
                   session: Session = Depends(db)):
        out = _setup(lambda: first_run.save_site(session, body.model_dump()))
        _audit(session, request, user, "setup.site", out["code"], out)
        session.commit()
        return out

    @app.post("/api/setup/growth")
    def setup_growth(request: Request, user: User = Depends(admin_user),
                     session: Session = Depends(db)):
        report = _setup(lambda: first_run.install_growth(settings))
        _audit(session, request, user, "setup.growth", "install", {"report": report})
        session.commit()
        return {"report": report}

    @app.post("/api/setup/finish")
    def setup_finish(request: Request, user: User = Depends(admin_user),
                     session: Session = Depends(db)):
        first_run.finish(session, settings)
        _audit(session, request, user, "setup.finish", None)
        session.commit()
        return {"done": True}

    # ------------------------------------------------------------------ auth

    @app.post("/api/login")
    def login(body: LoginIn, request: Request, response: Response,
              session: Session = Depends(db)):
        throttle.check(request, "login", body.username, session)
        user = session.scalar(select(User).filter_by(username=body.username))
        # always run scrypt, so the time taken does not tell which usernames exist
        with scrypt_slots.slot():
            good = verify_password(body.password, user.password_hash if user else _DUMMY_HASH)
        ok = bool(user and user.is_active and good)
        locked = False
        if not ok:
            locked = throttle.fail(request, "login", body.username, session)
        else:
            throttle.clear(request, "login", body.username, session)
        # a name that matches no account may be a password typed in the wrong field: only a tag
        typed = body.username if user else login_name_tag(secret, body.username)
        trust = read_token(secret, "trust", request.cookies.get(TRUST_COOKIE)) if ok else None
        # a browser the user trusted at the code step: the password is enough here. Signing
        # out everywhere, a new password or a reset of the second factor end the trust.
        trusted = bool(ok and user.totp_secret and settings.trusted_device_days > 0 and trust
                       and trust.get("uid") == user.id and trust.get("s") == _stamp(user))
        if not ok:
            _audit(session, request, None, "login_failed", typed)
        elif not user.totp_secret or trusted:  # with a code step, routes/mfa.py writes "login"
            _audit(session, request, user, "login", typed,
                   {"factor": "trusted-device"} if trusted else None)
        if locked:  # an address or a name is locked: one row, the refused attempts write none
            _audit(session, request, None, "login_throttled", typed)
        session.commit()
        if not ok:
            raise HTTPException(401, "invalid username or password")
        if user.totp_secret and not trusted:
            # the password is right; the session waits for the code (POST /api/login/totp)
            response.set_cookie(
                MFA_COOKIE, sign_token(secret, "mfa", {"uid": user.id, "s": _stamp(user)},
                                       MFA_SECONDS),
                httponly=True, samesite="strict", max_age=MFA_SECONDS, path="/api/login",
                secure=settings.secure_cookies or request.url.scheme == "https")
            return {"mfa": "code", "trust_days": settings.trusted_device_days}
        user.last_login_at = dt.datetime.now()
        session.commit()
        set_session_cookie(request, response, user)
        # a trusted browser gets here with a second factor already set up: nothing to enrol
        enrol = mfa_required(user) and not user.totp_secret
        return {**_me(user), "mfa": "enrol" if enrol else None}

    @app.post("/api/logout")
    def logout(request: Request, response: Response, session: Session = Depends(db)):
        """Sign out this browser: the cookie goes, and its token is refused from now on (a copy
        of it stops working too). The user's other sessions stay."""
        user = session_user(request, session)
        if user is not None:
            token = read_session_token(secret, request.cookies.get(COOKIE))
            session.add(RevokedSession(user_id=user.id, nonce=token["n"], exp=token["exp"]))
            _audit(session, request, user, "logout", f"user:{user.username}")
            session.commit()
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.post("/api/logout/all")
    def logout_all(request: Request, response: Response, user: User = Depends(current_user),
                   session: Session = Depends(db)):
        """Sign out everywhere: every session of this user ends, on every device, by raising
        the user's session epoch."""
        u = session.get(User, user.id)
        u.session_epoch = (u.session_epoch or 0) + 1
        _audit(session, request, u, "logout_all", f"user:{u.username}")
        session.commit()
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(user: User = Depends(current_user), session: Session = Depends(db)):
        from .. import siteconf

        # the site's alert flag colours: every page draws flags
        return {**_me(user), "mfa": mfa_state(user),
                "alert_colors": siteconf.stored(session).get("alert_colors") or {}}

    # a user's own settings on the server (chart workspaces, saved study queries), small
    # a workspace keeps its name as the user wrote it ("My audit · CT 2026 H2"): any printable text
    PREF_KEY = re.compile(r"(workspace[^\x00-\x1f\x7f/\\]{0,100}|studies\.saved)")

    @app.get("/api/me/prefs/{key}")
    def get_pref(key: str, user: User = Depends(current_user),
                 session: Session = Depends(db)):
        from ..db.models import UserPref

        if not PREF_KEY.fullmatch(key):
            raise HTTPException(400, "unknown preference")
        row = session.scalar(select(UserPref).filter_by(user_id=user.id, key=key))
        return {"key": key, "value": row.value if row else None}

    @app.put("/api/me/prefs/{key}")
    def put_pref(key: str, body: dict = Body(...), user: User = Depends(current_user),  # noqa: B008
                 session: Session = Depends(db)):
        from ..db.models import UserPref

        if not PREF_KEY.fullmatch(key):
            raise HTTPException(400, "unknown preference")
        value = body.get("value")
        if len(json.dumps(value)) > 256_000:
            raise HTTPException(413, "preference too large")
        row = session.scalar(select(UserPref).filter_by(user_id=user.id, key=key))
        if row is None:
            if session.scalar(select(func.count()).select_from(UserPref)
                              .filter_by(user_id=user.id)) >= 100:
                raise HTTPException(400, "too many saved preferences")
            row = UserPref(user_id=user.id, key=key)
            session.add(row)
        row.value = value
        row.updated_at = clock()
        session.commit()
        return {"key": key, "saved": True}

    # ------------------------------------------------------------------ shared views
    # The route modules (api/routes/) get create_app's helpers through one namespace, and add
    # their own for the modules after them; registration order is route-matching order.
    _shared = SimpleNamespace()

    def shared(names: dict) -> SimpleNamespace:
        _shared.__dict__.update(names)
        return _shared

    from .routes import views as _r_views

    _got = _r_views.register(app, shared(locals()))
    shared(_got)


    @app.get("/api/overview")
    def overview(user: User = Depends(current_user), session: Session = Depends(db)):
        return data.overview(session, clock(), settings.specs_dir)

    @app.get("/api/overview/more")
    def overview_more(user: User = Depends(current_user), session: Session = Depends(db)):
        """The overview's slower panels: doses vs DRL, rooms this week, work to act on."""
        registers = bool(user.role_set() & {"exporter", "admin"})
        return rc.get(session, "overview-more", (registers, clock().strftime("%Y-%m-%d %H")),
                      lambda: data.overview_more(session, clock(), registers))

    @app.get("/api/devices")
    def devices(user: User = Depends(current_user), session: Session = Depends(db)):
        # counts per device and modality over every study: shared for the cache's ttl
        return rc.get(session, "devices", (), lambda: data.devices(session))

    @app.patch("/api/devices/{device_id}")
    def device_patch(device_id: int, body: DevicePatch, request: Request,
                     user: User = Depends(admin_user), session: Session = Depends(db)):
        patch = body.model_dump(exclude_unset=True)
        return admin_write(session, request, user, "device.update", f"device:{device_id}",
                           lambda: admin.update_device(session, device_id, patch))

    @app.post("/api/devices/merge")
    def device_merge(body: MergeIn, request: Request, user: User = Depends(admin_user),
                     session: Session = Depends(db)):
        return admin_write(session, request, user, "device.merge",
                           f"device:{body.survivor_id}",
                           lambda: admin.merge_devices(session, body.record_ids,
                                                       body.survivor_id, body.display_name))

    @app.post("/api/devices/{device_id}/split")
    def device_split(device_id: int, request: Request, user: User = Depends(admin_user),
                     session: Session = Depends(db)):
        return admin_write(session, request, user, "device.split", f"device:{device_id}",
                           lambda: admin.split_device(session, device_id))

    @app.post("/api/devices/merge-suggestions/dismiss")
    def device_dismiss(body: DismissIn, request: Request, user: User = Depends(admin_user),
                       session: Session = Depends(db)):
        return admin_write(session, request, user, "device.merge_dismissed",
                           ",".join(map(str, body.record_ids)),
                           lambda: admin.dismiss_suggestion(session, body.record_ids))

    @app.get("/api/drl")
    def drl(user: User = Depends(current_user)):
        return data.drl()

    @app.get("/api/drl/sets")
    def drl_sets(user: User = Depends(current_user), session: Session = Depends(db)):
        from .. import drl as drl_mod

        return drl_mod.reference_sets(session)

    @app.get("/api/regulations")
    def regulations_list(user: User = Depends(current_user), session: Session = Depends(db)):
        """The normative documents (Regulatory framework page): the core ones and the active
        country pack's."""
        from .. import pack, regulations

        return regulations.documents(pack.active(session).key)

    @app.get("/api/regulations/codes/{system}")
    def regulations_codes(system: str, user: User = Depends(current_user)):
        """One bundled code list, each code with the nomenclator codes that lead to it."""
        from .. import regulations

        out = regulations.codes(system)
        if out is None:
            raise HTTPException(404, f"unknown code system {system!r}")
        return out

    @app.get("/api/drl/sets/{key}")
    def drl_set(key: str, user: User = Depends(current_user), session: Session = Depends(db)):
        from .. import drl as drl_mod

        try:
            return drl_mod.reference_values(session, key)
        except drl_mod.DRLError as e:
            raise HTTPException(404, str(e)) from e

    def _period(start: dt.date | None, end: dt.date | None) -> tuple[dt.date, dt.date]:
        end = end or clock().date()
        start = start or end - dt.timedelta(days=365)
        if start > end:
            raise HTTPException(400, "start is after end")
        if end >= dt.date.max:
            raise HTTPException(400, "end is too far in the future")
        return start, end

    def _no_period_in(q: str) -> None:
        """Local DRLs take their period from start/end, which the set records: a date: in the
        selection would narrow it without saying so."""
        if any(t.key == "date" for t in querylang.parse(q)):
            raise querylang.QueryError("the period is set by From and To: remove date: from the "
                                  "selection")

    def _period_conds(q: str, start: dt.date, end: dt.date, session: Session) -> list:
        _no_period_in(q)
        return [*querylang.checked_conditions(q, clock(), device_registry.overrides(session)),
                Study.study_datetime >= dt.datetime.combine(start, dt.time()),
                Study.study_datetime < dt.datetime.combine(end + dt.timedelta(days=1),
                                                           dt.time())]

    @app.get("/api/drl/local/propose")
    def local_drl_propose(q: str = "origin:local", start: dt.date | None = None,
                          end: dt.date | None = None, grid: str = "",
                          min_n: int = 10, estimated: bool = False, rule: str = "pooled",
                          p75_n: int = 30, scope: str = "all",
                          user: User = Depends(current_user), session: Session = Depends(db)):
        """Proposed local DRLs: P75 from p75_n values, else the median (rule pooled), or the
        ICRP 135 room rule; see localdrl.py."""
        from .. import localdrl

        start, end = _period(start, end)
        try:
            out = rc.get(session, "local-drl-propose",
                         (q, start, end, grid, min_n, estimated, rule, p75_n, scope),
                         lambda: localdrl.propose(session, _period_conds(q, start, end, session),
                                                  grid, max(min_n, 1), estimated, rule,
                                                  max(p75_n, 1), scope))
        except localdrl.LocalDRLError as e:
            raise HTTPException(400, str(e)) from e
        return {**out, "start": start.isoformat(), "end": end.isoformat(), "q": q}

    @app.get("/api/protocols/compare")
    def protocols_compare(region: str, system: str = "",  # "": the installation's CT exam codes
                          q: str = "origin:local", start: dt.date | None = None,
                          end: dt.date | None = None, grid: str = "icrp",
                          by: str = "protocol", by_device: bool = True, min_n: int = 10,
                          estimated: bool = False, user: User = Depends(reports_user),
                          session: Session = Depends(db)):
        """The protocols of one CT region side by side, per ICRP 135 patient group:
        distributions of dose and technique, dose rank; see protocols.py."""
        from .. import protocols

        start, end = _period(start, end)
        try:
            out = protocols.compare(session, _period_conds(q, start, end, session), region,
                                    system=system, grid=grid, by=by, by_device=by_device,
                                    min_n=max(min_n, 1), estimated_weights=estimated)
        except protocols.ProtocolsError as e:
            raise HTTPException(400, str(e)) from e
        return {**out, "start": start.isoformat(), "end": end.isoformat(), "q": q}

    @app.post("/api/drl/local")
    def local_drl_adopt(body: LocalDRLIn, request: Request, user: User = Depends(admin_user),
                        session: Session = Depends(db)):
        from .. import localdrl

        _no_period_in(body.q)
        try:
            rs = localdrl.adopt(session, body.rows, name=body.name, grid=body.grid,
                                start=body.start, end=body.end, min_n=body.min_n,
                                query=body.q + ("" if body.estimated
                                                else " (estimated weights left out)"),
                                now=clock(), rule=body.rule, p75_n=body.p75_n)
        except localdrl.LocalDRLError as e:
            session.rollback()
            raise HTTPException(400, str(e)) from e
        _audit(session, request, user, "drl.local.adopt", rs.key,
               {"name": rs.name, "values": len(rs.values), "grid": body.grid,
                "start": body.start.isoformat(), "end": body.end.isoformat()})
        session.commit()
        return {"key": rs.key, "name": rs.name, "values": len(rs.values)}

    @app.delete("/api/drl/sets/{key}")
    def drl_set_delete(key: str, request: Request, user: User = Depends(admin_user),
                       session: Session = Depends(db)):
        from .. import localdrl

        try:
            out = localdrl.delete(session, key)
        except localdrl.LocalDRLError as e:
            raise HTTPException(400, str(e)) from e
        _audit(session, request, user, "drl.local.delete", key, out)
        session.commit()
        return out

    @app.get("/api/drl/local/review")
    def local_drl_review(request: Request, set: str, q: str = "origin:local",
                         start: dt.date | None = None, end: dt.date | None = None,
                         min_n: int = 10, format: str = "json",
                         user: User = Depends(current_user), session: Session = Depends(db)):
        """An adopted local set against a new period (yearly review); json or xlsx."""
        from .. import localdrl

        start, end = _period(start, end)
        if format not in ("json", "xlsx"):
            raise HTTPException(400, "format is json|xlsx")
        try:
            rep = localdrl.review(session, set, _period_conds(q, start, end, session),
                                  max(min_n, 1))
        except localdrl.LocalDRLError as e:
            raise HTTPException(404, str(e)) from e
        rep = {**rep, "start": start.isoformat(), "end": end.isoformat(), "q": q}
        if format == "json":
            return rep
        _exporter(user)
        _audit(session, request, user, "report", f"drl.local.review:{set}", {"q": q})
        session.commit()
        info = {"Perioada": f"{start.isoformat()} – {end.isoformat()}", "Selecție": q,
                "Generat": clock().isoformat(sep=" ", timespec="seconds"),
                "De": user.display_name or user.username}
        return _file(lambda fh: localdrl.write_review_xlsx(rep, fh, info), "xlsx",
                     f"revizuire-nrd-local-{end:%Y%m%d}", clock())

    @app.get("/api/drl/compare")
    def drl_compare(q: str = "origin:local", set: str = "", by: str = "facility",
                    min_n: int = 20, estimated: bool = False,
                    user: User = Depends(current_user), session: Session = Depends(db)):
        from .. import drl as drl_mod
        from .. import pack

        set = set or pack.default_set(session)
        try:
            return rc.get(session, "drl-compare", (q, set, by, min_n, estimated),
                          lambda: data.drl_compare(session, q, clock(), set, by, max(min_n, 1),
                                                   estimated))
        except drl_mod.DRLError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/modalities")
    def modalities(user: User = Depends(current_user)):
        from ..modality_profiles import PROFILES

        return PROFILES

    @app.get("/api/studies")
    def studies(q: str = "", sort: str = "date", dir: str = "desc", page: int = 1,
                size: int = 50, user: User = Depends(current_user),
                session: Session = Depends(db)):
        now = clock()

        def count(compute):
            # the total, reused while paging and sorting: exact while no study arrives (the newest
            # id is in the key), per minute for relative dates, and up to the ttl after a reclassify
            newest = session.scalar(select(func.max(Study.id)))
            return rc.get(session, "studies-total",
                          (q, newest, now.replace(second=0, microsecond=0)), compute)

        return data.studies(session, q, sort, dir, max(page, 1), min(max(size, 1), 500), now,
                            count=count)

    @app.get("/api/studies/{study_id}")
    def study(study_id: int, user: User = Depends(current_user),
              session: Session = Depends(db)):
        out = data.study_page(session, study_id, settings.data_dir)
        if out is None:
            raise HTTPException(404, "study not found")
        if "admin" in user.role_set():  # sending to the PACS: admin only
            from ..db.models import Study as _Study
            from ..net import nodes, pacs_sr

            node, _mods = nodes.qr_node(session, settings)
            out["pacs_sr"] = pacs_sr.status(session, session.get(_Study, study_id),
                                            node.aet if node is not None else None)
        iq = out["image_quality"]
        if iq:
            from ..imagequality import grading

            sums = grading.summary(session, [im["sop"] for im in iq["images"]], user.id)
            iq["can_grade"] = bool(user.role_set() & {"reader", "admin"})
            for im in iq["images"]:
                im["grades"] = sums.get(im.pop("sop"))
        if iq and not user.role_set() & {"pid", "admin", "reader"}:
            # the image itself may carry burned-in identifiers: pid/admin only
            iq["preview_hidden"] = True
            for im in iq["images"]:
                im["preview"] = False
        return out

    @app.get("/api/studies/{study_id}/patient-studies")
    def patient_studies(study_id: int, user: User = Depends(current_user),
                        session: Session = Depends(db)):
        out = data.patient_studies(session, study_id)
        if out is None:
            raise HTTPException(404, "study not found")
        return out

    # ------------------------------------------------------------------ plan of measures
    from .routes import measures as _r_measures

    _got = _r_measures.register(app, shared(locals()))
    shared(_got)


    from .routes import grading as _r_grading

    _got = _r_grading.register(app, shared(locals()))
    shared(_got)

    from .routes import classification as _r_classification

    _got = _r_classification.register(app, shared(locals()))
    shared(_got)

    from .routes import users as _r_users

    _got = _r_users.register(app, shared(locals()))
    shared(_got)

    from .routes import mfa as _r_mfa

    _got = _r_mfa.register(app, shared(locals()))
    shared(_got)

    from .routes import dicom as _r_dicom

    _got = _r_dicom.register(app, shared(locals()))
    shared(_got)

    # ------------------------------------------------------------------ HIS servers

    def _his(fn):
        from ..his import servers

        try:
            return fn(servers)
        except servers.ServerError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/his/status")
    def his_status(user: User = Depends(current_user), session: Session = Depends(db)):
        from ..db.models import AppSetting, HisLookup, HisServer
        from ..his import servers

        row = session.get(AppSetting, servers.STATUS_KEY)
        worker = dict(row.value or {}) if row else None
        if worker and worker.get("at"):
            age = (clock() - dt.datetime.fromisoformat(worker["at"])).total_seconds()
            worker["stale"] = age > 600
        queue = dict(session.execute(select(HisLookup.status, func.count())
                                     .group_by(HisLookup.status)).all())
        return {"worker": worker, "queue": queue, "waiting": his_waiting(session),
                "servers": [servers.as_dict(s) if "admin" in user.role_set()
                            else {"id": s.id, "name": s.name, "enabled": s.enabled}
                            for s in session.scalars(select(HisServer).order_by(HisServer.name))]}
    from .routes import live as _r_live

    _got = _r_live.register(app, shared(locals()))
    shared(_got)
    his_waiting = _got["his_waiting"]

    from .routes import alerts as _r_alerts

    _got = _r_alerts.register(app, shared(locals()))
    shared(_got)

    from .routes import settings as _r_settings

    _got = _r_settings.register(app, shared(locals()))
    shared(_got)

    from .routes import rules as _r_rules

    _got = _r_rules.register(app, shared(locals()))
    shared(_got)

    from .routes import exports as _r_exports

    _got = _r_exports.register(app, shared(locals()))
    shared(_got)
    _exporter = _got["_exporter"]
    _file = _got["_file"]


    from .routes import reports as _r_reports

    _got = _r_reports.register(app, shared(locals()))
    shared(_got)

    # ------------------------------------------------------------------ pages

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, session: Session = Depends(db)):
        if first_run.needs_admin(session):
            return RedirectResponse("/setup", status_code=303)
        signed_in = session_user(request, session)
        # signed in already; but one who still has to set up a second factor does it here
        if signed_in is not None and not (mfa_required(signed_in) and not signed_in.totp_secret):
            return RedirectResponse("/", status_code=303)
        # the site's name, so users see which installation this is (shown before sign-in)
        site = (first_run.site_name(session) or "").strip()
        tag = f'<p class="login-site">{_html.escape(site)}</p>' if site else ""
        html = LOGIN_HTML.read_text(encoding="utf-8").replace("<!--site-->", tag, 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request, session: Session = Depends(db)):
        if not first_run.needs_admin(session):
            user = optional_user(request, session)
            if user is None:
                return RedirectResponse("/login", status_code=303)
            if "admin" not in user.role_set():
                raise HTTPException(403, "the admin role is required")
        return FileResponse(SETUP_HTML, headers={"Cache-Control": "no-store"})

    page_cache: dict[str, tuple[int, str]] = {}  # file -> (modified time, text)

    def page_html(name: str) -> str:
        """A page's HTML, read again only when its file changed."""
        path = WEB / name
        mtime = path.stat().st_mtime_ns
        hit = page_cache.get(name)
        if hit is None or hit[0] != mtime:
            hit = page_cache[name] = (mtime, path.read_text(encoding="utf-8"))
        return hit[1]

    @app.get("/{page:path}", response_class=HTMLResponse)
    def pages(page: str, request: Request, session: Session = Depends(db)):
        if page in OLD_PAGES:  # renamed pages: old bookmarks keep working
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"/{OLD_PAGES[page]}{query}", status_code=301)
        if page.startswith(("assets/", "api/")) or page not in PAGES:
            raise HTTPException(404)
        if session_user(request, session) is None:
            if first_run.needs_admin(session):
                return RedirectResponse("/setup", status_code=303)
            # back to this page after signing in; a cookie that no longer works means the
            # session ended (signed out elsewhere, expired, password or roles changed)
            here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            params = {"next": here} if page else {}
            if request.cookies.get(COOKIE):
                params["expired"] = "1"
            query = f"?{urlencode(params)}" if params else ""
            return RedirectResponse(f"/login{query}", status_code=303)
        html = page_html(PAGES[page])
        origin = _html.escape(str(request.base_url).rstrip("/"), quote=True)
        html = re.sub(r"<html(\s|>)", lambda m: f'<html data-api="{origin}"{m.group(1)}', html,
                      count=1)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    app.mount("/assets", RevalidatedStatic(directory=WEB / "assets"), name="assets")

    @app.exception_handler(querylang.QueryError)
    def bad_query(request: Request, exc: querylang.QueryError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(HTTPException)
    def http_error(request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    # route order: pages catch-all must come after the API; FastAPI matches in order of
    # registration, and the static mount is checked before routes for /assets.
    app.router.routes.sort(key=lambda r: getattr(r, "path", "") == "/{page:path}")
    return app


def _me(user: User) -> dict:
    return {"username": user.username, "name": user.display_name,
            "roles": sorted(user.role_set())}


_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))  # verified against for unknown users


# audited, but they change no data: the cached answers stay valid
# (a reader's grade changes no cached answer either)
_READ_ONLY_ACTIONS = {"login", "login_failed", "login_throttled", "logout", "logout_all",
                      "user.totp.enrol", "user.totp.disable", "user.totp.reset",
                      "user.totp.recovery_new",
                      "identify", "export", "report", "iq.image", "iq.grade"}


def _audit(session: Session, request: Request, user: User | None, action: str,
           target: str | None, detail: dict | None = None) -> None:
    cache = getattr(getattr(request, "app", None), "state", None)
    cache = getattr(cache, "result_cache", None)
    if cache is not None and action not in _READ_ONLY_ACTIONS:
        cache.clear()  # something changed through the UI: the heavy answers are recomputed
    session.add(AuditLog(user_id=user.id if user else None,
                         username=user.username if user else None, action=action,
                         target=target[:250] if isinstance(target, str) else target, detail=detail,
                         remote_addr=request.client.host if request.client else None))
