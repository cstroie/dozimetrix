"""DICOM nodes, receiver and Q/R status, and the backup status."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...db.models import DicomNode, User
from ..app import NodeIn, _audit, _host_ips  # imported when create_app() runs


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_user = h.admin_user
    clock = h.clock
    current_user = h.current_user
    db = h.db
    settings = h.settings

    # ------------------------------------------------------------------ DICOM nodes

    def _nodes(fn):
        from ...net import nodes

        try:
            return fn(nodes)
        except nodes.NodeError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/dicom/status")
    def dicom_status(request: Request, user: User = Depends(current_user),
                     session: Session = Depends(db)):
        import datetime as _dt

        from ...net import nodes, qr

        is_admin = "admin" in user.role_set()
        if is_admin:
            nodes.import_config(session, settings)
            session.commit()
        today = clock().date()
        done = qr.done_days(session)
        days = [(today - _dt.timedelta(days=i)).isoformat() for i in range(119, -1, -1)]
        web_port = request.url.port or (443 if request.url.scheme == "https" else 80)
        return {
            "local": {"aet": settings.dicom_aet, "port": settings.dicom_port,
                      "bind": settings.dicom_bind, "ips": _host_ips(),
                      "web": f"{request.url.hostname}:{web_port}",
                      "web_listen": f"{settings.web_host}:{settings.web_port}",
                      "allowed": nodes.allowed_senders(session, settings.dicom_allowed_aets)
                      if is_admin else []},
            "receiver": nodes.read_status(session, nodes.RECEIVER_KEY, stale_after=120),
            "qr": nodes.read_status(session, nodes.QR_KEY, stale_after=nodes.QR_STALE_S),
            "coverage": [{"date": d, "done": d in done} for d in days],
            "nodes": [nodes.as_dict(n) if is_admin else {"id": n.id, "name": n.name}
                      for n in session.scalars(select(DicomNode).order_by(DicomNode.name))],
        }

    @app.get("/api/backup/status")
    def backup_status(user: User = Depends(admin_user)):
        """Read-only: when deploy/backup/dozimetrix-backup last finished well (its marker file)."""
        marker = Path(settings.data_dir) / "backup-last-ok"
        try:
            ts = int(marker.read_text().strip())
        except (OSError, ValueError):
            return {"state": "never", "last_ok": None, "age_h": None, "max_hours": 26}
        last = dt.datetime.fromtimestamp(ts, dt.UTC)
        age_h = max(0.0, (dt.datetime.now().timestamp() - ts) / 3600)
        return {"state": "ok" if age_h <= 26 else "stale", "last_ok": last.isoformat(),
                "age_h": round(age_h, 1), "max_hours": 26}

    @app.post("/api/dicom/nodes")
    def dicom_create(body: NodeIn, request: Request, user: User = Depends(admin_user),
                     session: Session = Depends(db)):
        n = _nodes(lambda nodes: nodes.create(session, body.model_dump(exclude_unset=True)))
        from ...net.nodes import as_dict

        out = as_dict(n)
        _audit(session, request, user, "dicom_node.create", f"node:{n.name}",
               {k: v for k, v in out.items() if k != "last_echo"})
        session.commit()
        return out

    @app.patch("/api/dicom/nodes/{node_id}")
    def dicom_update(node_id: int, body: NodeIn, request: Request,
                     user: User = Depends(admin_user), session: Session = Depends(db)):
        n, changes = _nodes(lambda nodes: nodes.update(
            session, node_id, body.model_dump(exclude_unset=True)))
        _audit(session, request, user, "dicom_node.update", f"node:{n.name}", changes)
        session.commit()
        return {"id": n.id, "changes": changes}

    @app.delete("/api/dicom/nodes/{node_id}")
    def dicom_delete(node_id: int, request: Request, user: User = Depends(admin_user),
                     session: Session = Depends(db)):
        d = _nodes(lambda nodes: nodes.delete(session, node_id))
        _audit(session, request, user, "dicom_node.delete", f"node:{d['name']}", d)
        session.commit()
        return {"deleted": d["name"]}

    @app.post("/api/dicom/nodes/{node_id}/echo")
    def dicom_echo(node_id: int, request: Request, user: User = Depends(admin_user),
                   session: Session = Depends(db)):
        res = _nodes(lambda nodes: nodes.echo(session, node_id, settings.dicom_aet))
        session.commit()
        return res

    return {
        "_nodes": _nodes,
        "backup_status": backup_status,
        "dicom_create": dicom_create,
        "dicom_delete": dicom_delete,
        "dicom_echo": dicom_echo,
        "dicom_status": dicom_status,
        "dicom_update": dicom_update,
    }
