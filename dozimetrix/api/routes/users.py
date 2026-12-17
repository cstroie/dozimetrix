"""Users, roles, the audit log and password changes."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from ...db.models import User
from ..app import PasswordIn, UserIn, _audit  # imported when create_app() runs


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_user = h.admin_user
    current_user = h.current_user
    db = h.db
    set_session_cookie = h.set_session_cookie

    # ------------------------------------------------------------------ users, audit

    def _users(fn):
        from ... import users

        try:
            return fn(users)
        except users.UserError as e:
            raise HTTPException(400, str(e)) from e

    @app.put("/api/me/password")
    def my_password(body: PasswordIn, request: Request, response: Response,
                    user: User = Depends(current_user), session: Session = Depends(db)):
        """Change one's own password (the account menu)."""
        u = session.get(User, user.id)
        with h.scrypt_slots.slot():
            _users(lambda m: m.change_own_password(u, body.current, body.new))
        _audit(session, request, u, "user.password", f"user:{u.username}")
        session.commit()
        set_session_cookie(request, response, u)  # other sessions of this user end here
        return {"ok": True}

    @app.get("/api/users")
    def user_list(user: User = Depends(admin_user), session: Session = Depends(db)):
        from ... import users

        rows = users.listing(session)
        need = set(h.settings.mfa_required_roles)
        for r in rows:
            r["totp_required"] = bool(need & set(r["roles"]))
        return {"users": rows, "roles": users.ROLE_HELP}

    @app.post("/api/users")
    def user_create(body: UserIn, request: Request, user: User = Depends(admin_user),
                    session: Session = Depends(db)):
        from ... import users

        u = _users(lambda m: m.create(session, body.model_dump(exclude_unset=True)))
        _audit(session, request, user, "user.create", f"user:{u.username}",
               {"roles": u.roles, "name": u.display_name})
        session.commit()
        return users.as_dict(u)

    @app.patch("/api/users/{username}")
    def user_update(username: str, body: UserIn, request: Request, response: Response,
                    user: User = Depends(admin_user), session: Session = Depends(db)):
        from ... import users

        u, changes = _users(lambda m: m.update(session, user, username,
                                               body.model_dump(exclude_unset=True)))
        _audit(session, request, user, "user.update", f"user:{u.username}", changes)
        session.commit()
        if u.id == user.id:  # an admin editing themself stays logged in here
            set_session_cookie(request, response, u)
        return {**users.as_dict(u), "changes": changes}

    @app.delete("/api/users/{username}")
    def user_delete(username: str, request: Request, user: User = Depends(admin_user),
                    session: Session = Depends(db)):
        gone = _users(lambda m: m.remove(session, user, username))
        _audit(session, request, user, "user.delete", f"user:{username}", gone)
        session.commit()
        return {"ok": True}

    @app.get("/api/audit")
    def audit_log(limit: int = 200, action: str | None = None, user_name: str | None = None,
                  text: str | None = None, since: str | None = None,
                  before_id: int | None = None, user: User = Depends(admin_user),
                  session: Session = Depends(db)):
        import datetime as _dt

        from ... import users

        try:
            day = _dt.date.fromisoformat(since) if since else None
        except ValueError as e:
            raise HTTPException(400, "since is YYYY-MM-DD") from e
        return users.audit(session, min(max(limit, 1), 1000), action, user_name, text, day,
                           before_id)

    return {
        "_users": _users,
        "audit_log": audit_log,
        "my_password": my_password,
        "user_create": user_create,
        "user_delete": user_delete,
        "user_list": user_list,
        "user_update": user_update,
    }
