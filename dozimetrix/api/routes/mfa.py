"""The second factor: the code step of signing in, setting up and removing one's own TOTP,
and an admin resetting another user's."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ... import qrcode, secretbox, totp
from ...db.models import User
from ...security import hash_password, read_token, sign_token, verify_password
from ..app import MFA_COOKIE, TRUST_COOKIE, _audit, _me  # imported when create_app() runs

SETUP_COOKIE = "dt_totp_setup"
SETUP_SECONDS = 600


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class LoginCodeIn(CodeIn):
    trust: bool = False  # trust this browser: skip the code step for a while


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_user = h.admin_user
    current_user = h.current_user
    db = h.db
    secret = h.secret
    settings = h.settings

    def _secure(request: Request) -> bool:
        return settings.secure_cookies or request.url.scheme == "https"

    def _check(user: User, code: str) -> str | None:
        """'totp' or 'recovery' when the code is right (and spends it), else None."""
        step = totp.verify(secretbox.open_(secret, user.totp_secret), code, user.totp_last_step)
        if step is not None:
            user.totp_last_step = step
            return "totp"
        if totp.looks_like_recovery(code):
            wanted = totp.normalise_recovery(code)
            left = list(user.recovery_hashes or [])
            with h.scrypt_slots.slot():
                for i, hashed in enumerate(left):
                    if verify_password(wanted, hashed):
                        del left[i]
                        user.recovery_hashes = left
                        return "recovery"
        return None

    def _new_session(request: Request, response: Response, user: User) -> None:
        user.session_epoch = (user.session_epoch or 0) + 1  # sessions signed before end here
        h.set_session_cookie(request, response, user)

    @app.post("/api/login/totp")
    def login_totp(body: LoginCodeIn, request: Request, response: Response,
                   session: Session = Depends(db)):
        """The second step of signing in: the code from the app, or a recovery code."""
        import datetime as dt

        pending = read_token(secret, "mfa", request.cookies.get(MFA_COOKIE))
        user = session.get(User, pending["uid"]) if pending else None
        if (user is None or not user.is_active or not user.totp_secret
                or pending.get("s") != h._stamp(user)):
            raise HTTPException(401, "sign in again")
        h.throttle.check(request, "totp", user.username, session)
        factor = _check(user, body.code)
        if factor is None:
            locked = h.throttle.fail(request, "totp", user.username, session)
            _audit(session, request, None, "login_failed", user.username, {"factor": "totp"})
            if locked:
                _audit(session, request, None, "login_throttled", user.username)
            session.commit()
            raise HTTPException(401, "invalid code")
        h.throttle.clear(request, "totp", user.username, session)
        user.last_login_at = dt.datetime.now()
        trust = body.trust and settings.trusted_device_days > 0
        detail = {"factor": factor, "trust_device": trust}
        if factor == "recovery":
            detail["recovery_left"] = len(user.recovery_hashes or [])
        _audit(session, request, user, "login", user.username, detail)
        session.commit()
        response.delete_cookie(MFA_COOKIE, path="/api/login")
        if trust:
            seconds = int(settings.trusted_device_days * 86400)
            response.set_cookie(TRUST_COOKIE,
                                sign_token(secret, "trust", {"uid": user.id, "s": h._stamp(user)},
                                           seconds),
                                httponly=True, samesite="strict", max_age=seconds,
                                path="/api/login", secure=_secure(request))
        h.set_session_cookie(request, response, user)
        return {**_me(user), "recovery_left": len(user.recovery_hashes or [])}

    @app.post("/api/me/totp/setup")
    def totp_setup(request: Request, response: Response, user: User = Depends(current_user)):
        """A new secret to add to an authenticator app; nothing is stored until confirmed."""
        if user.totp_secret:
            raise HTTPException(400, "a second factor is already set up: remove it first")
        key = totp.new_secret()
        response.set_cookie(SETUP_COOKIE,
                            sign_token(secret, "totp-setup", {"uid": user.id, "k": key},
                                       SETUP_SECONDS),
                            httponly=True, samesite="strict", max_age=SETUP_SECONDS,
                            path="/api/me/totp", secure=_secure(request))
        address = totp.uri(key, user.username)
        return {"secret": key, "uri": address, "qr": qrcode.data_uri(address)}

    @app.post("/api/me/totp/confirm")
    def totp_confirm(body: CodeIn, request: Request, response: Response,
                     user: User = Depends(current_user), session: Session = Depends(db)):
        """The first code from the app proves it holds the secret; the recovery codes are
        shown once, here."""
        pending = read_token(secret, "totp-setup", request.cookies.get(SETUP_COOKIE))
        if not pending or pending.get("uid") != user.id:
            raise HTTPException(400, "the setup expired: start again")
        u = session.get(User, user.id)
        if u.totp_secret:
            raise HTTPException(400, "a second factor is already set up")
        h.throttle.check(request, "totp", u.username, session)
        step = totp.verify(pending["k"], body.code)
        if step is None:
            h.throttle.fail(request, "totp", u.username, session)
            session.commit()
            raise HTTPException(400, "the code does not match: check the phone's clock")
        codes = totp.new_recovery_codes()
        with h.scrypt_slots.slot():
            u.recovery_hashes = [hash_password(c) for c in codes]
        u.totp_secret = secretbox.seal(secret, pending["k"])
        u.totp_last_step = step
        _audit(session, request, u, "user.totp.enrol", f"user:{u.username}")
        _new_session(request, response, u)
        session.commit()
        response.delete_cookie(SETUP_COOKIE, path="/api/me/totp")
        return {"recovery_codes": codes}

    @app.post("/api/me/totp/disable")
    def totp_disable(body: CodeIn, request: Request, response: Response,
                     user: User = Depends(current_user), session: Session = Depends(db)):
        """Remove one's own second factor, with a current code; not when the roles need one."""
        u = session.get(User, user.id)
        if not u.totp_secret:
            raise HTTPException(400, "no second factor is set up")
        if h.mfa_required(u):
            raise HTTPException(400, "your roles need a second factor: an admin can reset it")
        h.throttle.check(request, "totp", u.username, session)
        if _check(u, body.code) is None:
            h.throttle.fail(request, "totp", u.username, session)
            session.commit()
            raise HTTPException(400, "invalid code")
        u.totp_secret = u.totp_last_step = u.recovery_hashes = None
        _audit(session, request, u, "user.totp.disable", f"user:{u.username}")
        _new_session(request, response, u)
        session.commit()
        return {"ok": True}

    @app.post("/api/me/totp/recovery")
    def totp_recovery(body: CodeIn, request: Request, user: User = Depends(current_user),
                      session: Session = Depends(db)):
        """Eight new recovery codes in place of the old ones, shown once. Only a code from the
        app is taken: a recovery code alone (a slip of paper) must not mint more of them."""
        u = session.get(User, user.id)
        if not u.totp_secret:
            raise HTTPException(400, "no second factor is set up")
        h.throttle.check(request, "totp", u.username, session)
        step = totp.verify(secretbox.open_(secret, u.totp_secret), body.code, u.totp_last_step)
        if step is None:
            h.throttle.fail(request, "totp", u.username, session)
            session.commit()
            raise HTTPException(400, "invalid code: use the code from the app")
        h.throttle.clear(request, "totp", u.username, session)
        u.totp_last_step = step
        codes = totp.new_recovery_codes()
        with h.scrypt_slots.slot():
            u.recovery_hashes = [hash_password(c) for c in codes]
        _audit(session, request, u, "user.totp.recovery_new", f"user:{u.username}")
        session.commit()
        return {"recovery_codes": codes}

    @app.post("/api/users/{username}/totp/reset")
    def totp_reset(username: str, request: Request, user: User = Depends(admin_user),
                   session: Session = Depends(db)):
        """A lost phone: the user's second factor goes and their sessions end. With a role
        that needs one, they set up a new one at the next sign-in."""
        from sqlalchemy import select

        u = session.scalar(select(User).filter_by(username=username))
        if u is None:
            raise HTTPException(404, "no such user")
        if u.id == user.id:
            raise HTTPException(400, "another admin resets your second factor")
        u.totp_secret = u.totp_last_step = u.recovery_hashes = None
        u.session_epoch = (u.session_epoch or 0) + 1
        _audit(session, request, user, "user.totp.reset", f"user:{u.username}")
        session.commit()
        return {"ok": True}

    return {}
