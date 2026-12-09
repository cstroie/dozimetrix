"""Alerts and their acknowledgement, incidents, follow-ups, the QA register, report digests and CT k-factors."""

from __future__ import annotations

from fastapi import Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import devices as device_registry
from ...db.models import User
from ..app import (  # imported when create_app() runs
    AckIn,
    AckManyIn,
    FollowupIn,
    IncidentIn,
    IncidentPatch,
    QAIn,
    _audit,
)


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_only = h.admin_only
    clock = h.clock
    current_user = h.current_user
    db = h.db
    reports_user = h.reports_user


    # ------------------------------------------------------------------ alerts

    def _alert_filters(rule, level, since, until, modality):
        import datetime as _dt

        try:
            return {"rule": rule or None, "level": level or None, "modality": modality or None,
                    "since": _dt.datetime.fromisoformat(since) if since else None,
                    "until": (_dt.datetime.fromisoformat(until) + _dt.timedelta(days=1))
                    if until else None}
        except ValueError as e:
            raise HTTPException(400, "since/until are YYYY-MM-DD") from e

    @app.get("/api/alerts")
    def alert_list(status: str = "open", limit: int = 50, offset: int = 0,
                   rule: str | None = None, level: str | None = None,
                   since: str | None = None, until: str | None = None,
                   modality: str | None = None, user: User = Depends(current_user),
                   session: Session = Depends(db)):
        from ... import alerts

        return alerts.listing(session, None if status == "all" else status,
                              min(max(limit, 1), 500), names=device_registry.device_names(session),
                              offset=max(offset, 0),
                              **_alert_filters(rule, level, since, until, modality))

    @app.get("/api/alerts/summary")
    def alert_summary(status: str = "open", rule: str | None = None, level: str | None = None,
                      since: str | None = None, until: str | None = None,
                      modality: str | None = None, user: User = Depends(current_user),
                      session: Session = Depends(db)):
        from ... import alerts

        return alerts.counts(session, None if status == "all" else status,
                             **_alert_filters(rule, level, since, until, modality))

    @app.post("/api/alerts/ack")
    def alert_ack_many(body: AckManyIn, request: Request, user: User = Depends(current_user),
                       session: Session = Depends(db)):
        from ... import alerts

        admin_only(user)
        if not body.ids or len(body.ids) > 1000:
            raise HTTPException(400, "1 to 1000 alert ids")
        n = alerts.acknowledge(session, body.ids, user.username, body.note, clock())
        _audit(session, request, user, "alert.ack", f"alerts:{n}",
               {"ids": body.ids[:50], "note": body.note})
        session.commit()
        return {"acknowledged": n}

    @app.get("/api/alerts/{alert_id}/studies")
    def alert_studies(alert_id: int, user: User = Depends(current_user),
                      session: Session = Depends(db)):
        from ... import alerts

        rows = alerts.window_studies(session, alert_id, names=device_registry.device_names(session))
        if rows is None:
            raise HTTPException(404, "alert not found")
        return rows

    @app.post("/api/alerts/{alert_id}/ack")
    def alert_ack(alert_id: int, body: AckIn, request: Request,
                  user: User = Depends(current_user), session: Session = Depends(db)):
        from ...db.models import Alert

        admin_only(user)
        a = session.get(Alert, alert_id)
        if a is None:
            raise HTTPException(404, "alert not found")
        a.status, a.ack_by, a.ack_at = "acknowledged", user.username, clock()
        a.ack_note = (body.note or "")[:1024] or None
        _audit(session, request, user, "alert.ack", f"alert:{alert_id}",
               {"study_id": a.study_id, "note": a.ack_note})
        session.commit()
        return {"id": a.id, "status": a.status, "ack_by": a.ack_by}

    @app.get("/api/followups")
    def followups(status: str | None = None, limit: int = 200,
                  user: User = Depends(reports_user), session: Session = Depends(db)):
        """High-dose follow-ups (fluoroscopy / interventional): pending = open or informed."""
        from ... import followup

        if status not in (None, "pending", *followup.STATUSES):
            raise HTTPException(400, "status is pending, " + ", ".join(followup.STATUSES))
        return followup.listing(session, status, clock().date(), max(1, min(limit, 1000)),
                                names=device_registry.device_names(session))

    @app.post("/api/followups/{followup_id}")
    def followup_update(followup_id: int, body: FollowupIn, request: Request,
                        user: User = Depends(current_user), session: Session = Depends(db)):
        from ... import followup

        admin_only(user)
        try:
            f = followup.update(session, followup_id, user.username, clock(),
                                status=body.status, outcome=body.outcome, note=body.note,
                                check_due=body.check_due)
        except followup.FollowupError as e:
            raise HTTPException(404 if "not found" in str(e) else 400, str(e)) from None
        _audit(session, request, user, "followup", f"followup:{followup_id}",
               {"study_id": f.study_id, "status": f.status, "outcome": f.outcome})
        session.commit()
        return {"id": f.id, "status": f.status}

    @app.get("/api/followups/{followup_id}/letter", response_class=HTMLResponse)
    def followup_letter(followup_id: int, request: Request, lang: str = "ro",
                        user: User = Depends(current_user), session: Session = Depends(db)):
        """The patient letter, ready to print. It names the patient: pid role, audited."""
        from ... import followup

        if "pid" not in user.role_set():
            raise HTTPException(403, "the pid role is required to see patient identifiers")
        try:
            page = followup.letter(session, followup_id, lang)
        except followup.FollowupError as e:
            raise HTTPException(400, str(e)) from None
        if page is None:
            raise HTTPException(404, "follow-up not found")
        _audit(session, request, user, "identify", f"followup-letter:{followup_id}")
        session.commit()
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.get("/api/incidents")
    def incidents(status: str | None = None, limit: int = 200,
                  user: User = Depends(reports_user), session: Session = Depends(db)):
        from ... import incidents as inc

        try:
            return inc.listing(session, status, max(1, min(limit, 1000)))
        except inc.IncidentError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/incidents/{incident_id}")
    def incident_detail(incident_id: int, user: User = Depends(reports_user),
                        session: Session = Depends(db)):
        from ... import incidents as inc

        out = inc.detail(session, incident_id)
        if out is None:
            raise HTTPException(404, "incident not found")
        return out

    @app.post("/api/incidents")
    def incident_open(body: IncidentIn, request: Request, user: User = Depends(current_user),
                      session: Session = Depends(db)):
        from ... import incidents as inc

        admin_only(user)
        try:
            i = inc.open_incident(session, user.username, clock(), alert_id=body.alert_id,
                                  study_id=body.study_id, title=body.title)
        except inc.IncidentError as e:
            raise HTTPException(404 if "not found" in str(e) else 400, str(e)) from None
        _audit(session, request, user, "incident", f"incident:{i.id}",
               {"alert_id": i.alert_id, "study_id": i.study_id})
        session.commit()
        return {"id": i.id, "status": i.status}

    @app.post("/api/incidents/{incident_id}")
    def incident_update(incident_id: int, body: IncidentPatch, request: Request,
                        user: User = Depends(current_user), session: Session = Depends(db)):
        """Change fields, add a note, close or reopen (action); every change is logged."""
        from ... import incidents as inc

        admin_only(user)
        fields = body.model_dump(exclude_unset=True)
        text, action = fields.pop("note", None), fields.pop("action", None)
        if action not in (None, "close", "reopen"):
            raise HTTPException(400, "action is close or reopen")
        now = clock()
        try:
            if action == "reopen":
                inc.reopen(session, incident_id, user.username, now, text or "")
                text = None
            if fields:
                inc.update(session, incident_id, user.username, now, **fields)
            if text:
                inc.note(session, incident_id, user.username, now, text)
            if action == "close":
                inc.close(session, incident_id, user.username, now)
        except inc.IncidentError as e:
            session.rollback()
            raise HTTPException(404 if "not found" in str(e) else 400, str(e)) from None
        _audit(session, request, user, "incident", f"incident:{incident_id}",
               {"fields": sorted(fields), "action": action})
        session.commit()
        return inc.detail(session, incident_id)

    @app.get("/api/digests")
    def digests_get(user: User = Depends(current_user), session: Session = Depends(db)):
        from ... import digests

        admin_only(user)
        return digests.load(session)

    @app.put("/api/digests")
    def digests_put(request: Request, items: list[dict] = Body(...),
                    user: User = Depends(current_user), session: Session = Depends(db)):
        """Replace the monthly digest schedules: name, recipients (to), study query (q)."""
        from ... import digests

        admin_only(user)
        try:
            out = digests.save(session, items)
        except digests.DigestError as e:
            raise HTTPException(400, str(e)) from None
        _audit(session, request, user, "digests", "digests", {"n": len(out)})
        session.commit()
        return out

    @app.get("/api/digests/{digest_id}/preview")
    def digest_preview(digest_id: str, user: User = Depends(current_user),
                       session: Session = Depends(db)):
        """The last month's digest as it would be mailed (nothing is sent)."""
        from ... import digests

        admin_only(user)
        d = next((x for x in digests.load(session) if x["id"] == digest_id), None)
        if d is None:
            raise HTTPException(404, "digest not found")
        now = clock()
        start, end = digests.previous_month(now)
        rep = digests.build(session, d["q"], start, end, now)
        subject, text, page = digests.render(d["name"], rep)
        return {"subject": subject, "text": text, "html": page, "data": rep}

    @app.get("/api/devices/{device_id}/qa")
    def device_qa(device_id: int, user: User = Depends(reports_user),
                  session: Session = Depends(db)):
        """The device's QA and calibration register, newest first."""
        from ... import qa

        return qa.entries(session, device_id)

    @app.post("/api/devices/{device_id}/qa")
    def device_qa_add(device_id: int, body: QAIn, request: Request,
                      user: User = Depends(current_user), session: Session = Depends(db)):
        from ... import qa

        admin_only(user)
        try:
            e = qa.add(session, device_id, user.username, **body.model_dump())
        except qa.QAError as exc:
            raise HTTPException(404 if "not found" in str(exc) else 400, str(exc)) from None
        _audit(session, request, user, "qa", f"device:{device_id}",
               {"kind": e.kind, "done_on": e.done_on.isoformat(), "factor": e.factor})
        session.commit()
        return {"id": e.id}

    @app.delete("/api/qa/{entry_id}")
    def device_qa_delete(entry_id: int, request: Request, user: User = Depends(current_user),
                         session: Session = Depends(db)):
        from ... import qa

        admin_only(user)
        try:
            device_id = qa.remove(session, entry_id)
        except qa.QAError as exc:
            raise HTTPException(404, str(exc)) from None
        _audit(session, request, user, "qa.delete", f"device:{device_id}", {"entry": entry_id})
        session.commit()
        return {"deleted": entry_id}

    @app.get("/api/qa/due")
    def qa_due(days: int = 30, user: User = Depends(reports_user),
               session: Session = Depends(db)):
        """QA tests and calibrations overdue or due within ``days``."""
        from ... import qa

        return qa.due(session, clock().date(), max(0, min(days, 365)),
                      names=device_registry.device_names(session))

    @app.get("/api/ct-kfactors")
    def ct_kfactors(user: User = Depends(current_user), session: Session = Depends(db)):
        """The DLP to effective dose coefficients entered for CT (none ship), with their source."""
        from ... import ctdose
        from ...db.models import CtKFactor

        return {"regions": list(ctdose.REGIONS),
                "rows": [{"region": c.region, "age_to_years": c.age_to_years,
                          "phantom_cm": c.phantom_cm, "k": c.k, "source": c.source}
                         for c in session.scalars(select(CtKFactor).order_by(
                             CtKFactor.region, CtKFactor.phantom_cm, CtKFactor.age_to_years))]}

    @app.put("/api/ct-kfactors")
    def ct_kfactors_put(request: Request, rows: list[dict] = Body(...),
                        user: User = Depends(current_user), session: Session = Depends(db)):
        """Replace the coefficients (an empty list removes them); admin, audited."""
        from ... import ctdose

        admin_only(user)
        try:
            parsed = [(str(r.get("region") or "").strip(),
                       None if r.get("age_to_years") in (None, "") else float(r["age_to_years"]),
                       int(r.get("phantom_cm")), float(r.get("k")), str(r.get("source") or ""))
                      for r in rows]
            n = ctdose.set_rows(session, parsed)
        except (ValueError, TypeError) as e:  # CtDoseError is a ValueError
            raise HTTPException(400, str(e)) from None
        _audit(session, request, user, "config", "ct-kfactors", {"rows": n})
        session.commit()
        return {"rows": n}

    @app.get("/api/alert-rules")
    def alert_rules(user: User = Depends(current_user), session: Session = Depends(db)):
        from ...db.models import AlertRule
        from ...seeds.loader import _toml

        seeded = {r["key"] for r in _toml("alert_rules.toml")["rule"]}
        return [_rule_dict(r, seeded) for r in session.scalars(select(AlertRule).order_by(AlertRule.id))]

    def _rule_dict(r, seeded: set[str]) -> dict:
        cols = ("id", "key", "name", "enabled", "kind", "modality", "metric", "threshold",
                "unit", "window_days", "max_age_days", "region", "severity", "notify", "note")
        return {**{c: getattr(r, c) for c in cols}, "custom": r.key not in seeded}

    return {
        "_alert_filters": _alert_filters,
        "_rule_dict": _rule_dict,
        "alert_ack": alert_ack,
        "alert_ack_many": alert_ack_many,
        "alert_list": alert_list,
        "alert_rules": alert_rules,
        "alert_studies": alert_studies,
        "alert_summary": alert_summary,
        "ct_kfactors": ct_kfactors,
        "ct_kfactors_put": ct_kfactors_put,
        "device_qa": device_qa,
        "device_qa_add": device_qa_add,
        "device_qa_delete": device_qa_delete,
        "digest_preview": digest_preview,
        "digests_get": digests_get,
        "digests_put": digests_put,
        "followup_letter": followup_letter,
        "followup_update": followup_update,
        "followups": followups,
        "incident_detail": incident_detail,
        "incident_open": incident_open,
        "incident_update": incident_update,
        "incidents": incidents,
        "qa_due": qa_due,
    }
