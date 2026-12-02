"""Shared views and page defaults."""

from __future__ import annotations

import json

from fastapi import Body, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...db.models import User
from ..app import _audit  # imported when create_app() runs


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_user = h.admin_user
    clock = h.clock
    current_user = h.current_user
    db = h.db

    # Workspaces and study queries an admin publishes for everyone (users keep their own in
    # user_pref). Everyone reads them; only admins write, and every write is audited.

    VIEW_KINDS = {"workspace", "study_query"}

    def _view_json(v) -> dict:
        return {"id": v.id, "kind": v.kind, "name": v.name, "value": v.value,
                "position": v.position, "updated_at": v.updated_at}

    def _view_body(body: dict, partial: bool) -> dict:
        out = {}
        if "kind" in body or not partial:
            if body.get("kind") not in VIEW_KINDS:
                raise HTTPException(400, "kind must be workspace or study_query")
            out["kind"] = body["kind"]
        if "name" in body or not partial:
            name = str(body.get("name") or "").strip()
            if not name or len(name) > 120:
                raise HTTPException(400, "a name of 1 to 120 characters is required")
            out["name"] = name
        if "value" in body or not partial:
            value = body.get("value")
            if not isinstance(value, dict) or not isinstance(value.get("q", ""), str):
                raise HTTPException(400, "value must be an object with a text q")
            if len(json.dumps(value)) > 256_000:
                raise HTTPException(413, "view too large")
            out["value"] = value
        if "position" in body:
            out["position"] = int(body["position"] or 0)
        return out

    def _view_clash(session: Session, kind: str, name: str, skip: int | None = None) -> None:
        from ...db.models import SharedView

        other = session.scalar(select(SharedView).filter_by(kind=kind, name=name))
        if other is not None and other.id != skip:
            raise HTTPException(409, f"a shared view named “{name}” already exists")

    @app.get("/api/views")
    def list_views(kind: str | None = None, user: User = Depends(current_user),
                   session: Session = Depends(db)):
        from ...db.models import SharedView

        stmt = select(SharedView).order_by(SharedView.position, SharedView.name)
        if kind:
            stmt = stmt.filter_by(kind=kind)
        return {"views": [_view_json(v) for v in session.scalars(stmt)]}

    @app.post("/api/views")
    def create_view(request: Request, body: dict = Body(...),  # noqa: B008
                    user: User = Depends(admin_user), session: Session = Depends(db)):
        from ...db.models import SharedView

        fields = _view_body(body, partial=False)
        _view_clash(session, fields["kind"], fields["name"])
        if "position" not in fields:  # new ones go last
            last = session.scalar(select(func.max(SharedView.position))
                                  .filter_by(kind=fields["kind"]))
            fields["position"] = (last or 0) + 1
        v = SharedView(**fields, created_by=user.id, updated_by=user.id, updated_at=clock())
        session.add(v)
        session.flush()
        _audit(session, request, user, "view.create", f"{v.kind}:{v.id}", {"name": v.name})
        session.commit()
        return _view_json(v)

    @app.put("/api/views/{view_id}")
    def update_view(view_id: int, request: Request, body: dict = Body(...),  # noqa: B008
                    user: User = Depends(admin_user), session: Session = Depends(db)):
        from ...db.models import SharedView

        v = session.get(SharedView, view_id)
        if v is None:
            raise HTTPException(404, "no such view")
        fields = _view_body({k: x for k, x in body.items() if k != "kind"}, partial=True)
        if "name" in fields:
            _view_clash(session, v.kind, fields["name"], skip=v.id)
        for k, x in fields.items():
            setattr(v, k, x)
        v.updated_by, v.updated_at = user.id, clock()
        _audit(session, request, user, "view.update", f"{v.kind}:{v.id}",
               {"name": v.name, "fields": sorted(fields)})
        session.commit()
        return _view_json(v)

    @app.delete("/api/views/{view_id}")
    def delete_view(view_id: int, request: Request, user: User = Depends(admin_user),
                    session: Session = Depends(db)):
        from ...db.models import SharedView

        v = session.get(SharedView, view_id)
        if v is None:
            raise HTTPException(404, "no such view")
        _audit(session, request, user, "view.delete", f"{v.kind}:{v.id}", {"name": v.name})
        session.delete(v)
        session.commit()
        return {"deleted": view_id}

    @app.post("/api/views/order")
    def order_views(request: Request, body: dict = Body(...),  # noqa: B008
                    user: User = Depends(admin_user), session: Session = Depends(db)):
        from ...db.models import SharedView

        ids = [int(i) for i in body.get("ids") or []]
        rows = {v.id: v for v in session.scalars(
            select(SharedView).filter_by(kind=body.get("kind")))}
        if set(ids) != set(rows):
            raise HTTPException(400, "ids must list every shared view of that kind once")
        for pos, i in enumerate(ids):
            rows[i].position = pos
        _audit(session, request, user, "view.order", body.get("kind"), {"ids": ids})
        session.commit()
        return {"ordered": len(ids)}

    # The filters a page opens with when the user has none of their own, set by an admin.
    # Field name -> type, per page; anything else is refused.
    PAGE_DEFAULTS = {
        "drl": {"q": str, "set": str, "by": str, "minN": int},
        "quality": {"q": str},
        "alerts": {"status": str, "rule": str, "level": str, "modality": str},
    }

    @app.get("/api/page-defaults")
    def get_page_defaults(user: User = Depends(current_user), session: Session = Depends(db)):
        from ...db.models import AppSetting

        out = {}
        for page in PAGE_DEFAULTS:
            row = session.get(AppSetting, f"page_default.{page}")
            out[page] = row.value if row and row.value else {}
        return out

    @app.put("/api/page-defaults/{page}")
    def put_page_defaults(page: str, request: Request, body: dict = Body(...),  # noqa: B008
                          user: User = Depends(admin_user), session: Session = Depends(db)):
        from ...db.models import AppSetting

        spec = PAGE_DEFAULTS.get(page)
        if spec is None:
            raise HTTPException(404, "no such page")
        unknown = set(body) - set(spec)
        if unknown:
            raise HTTPException(400, f"unknown fields: {', '.join(sorted(unknown))}")
        value = {}
        for k, x in body.items():
            if x is None or x == "":
                continue
            if not isinstance(x, spec[k]) or isinstance(x, bool) or len(str(x)) > 500:
                raise HTTPException(400, f"{k} must be a {spec[k].__name__}")
            value[k] = x
        key = f"page_default.{page}"
        row = session.get(AppSetting, key) or AppSetting(key=key)
        row.value = value
        session.add(row)
        _audit(session, request, user, "page_default.set", page, value)
        session.commit()
        return {"page": page, "value": value}

    # ------------------------------------------------------------------ data

    return {
        "PAGE_DEFAULTS": PAGE_DEFAULTS,
        "VIEW_KINDS": VIEW_KINDS,
        "_view_body": _view_body,
        "_view_clash": _view_clash,
        "_view_json": _view_json,
        "create_view": create_view,
        "delete_view": delete_view,
        "get_page_defaults": get_page_defaults,
        "list_views": list_views,
        "order_views": order_views,
        "put_page_defaults": put_page_defaults,
        "update_view": update_view,
    }
