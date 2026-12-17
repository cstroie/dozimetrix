"""The live event stream (/api/live, server-sent events) and the HIS server admin."""

from __future__ import annotations

import datetime as dt
import re

from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...db.models import User
from ..app import (  # imported when create_app() runs
    HisServerIn,
    _audit,
)

LIVE_TOPICS = {"pulse", "services", "dicom", "his", "studies", "alerts", "maintenance"}
LIVE_TOPIC_EVERY_S = {"studies": 15, "alerts": 60}  # list pages: scarce updates are enough
LIVE_SHARE_S = 2.5  # a topic computed this recently is shared between the open streams
LIVE_EVERY_S = 5  # heartbeats come every minute or so, HIS lookups every few seconds
LIVE_PING_S = 25
LIVE_RETRY_MS = 5000
LIVE_MAX_TOPICS = 20
LIVE_MAX_STREAMS = 8  # per user: a few tabs, each with one stream
LIVE_RECHECK_S = 30
LIVE_MAX_S = 600  # a stream ends after 10 min and the browser reopens it: no stale sockets


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    _his = h._his
    admin_user = h.admin_user
    clock = h.clock
    current_user = h.current_user
    db = h.db
    maker = h.maker
    secret = h.secret
    settings = h.settings


    # ------------------------------------------------------------------ live (SSE)
    # The receiver, PACS sync and HIS worker are separate processes that only meet the web
    # server in the database, so the stream reads a small snapshot every LIVE_EVERY_S and
    # sends a topic only when it changed. One open tab = one idle async task, no thread.

    def study_stamp(session, sid: int) -> dict | None:
        """A fingerprint of one study: its row, events, alerts, HIS outcome and patient."""
        from ...db.models import Alert, Event, HisLookup, Patient, Study

        st = session.get(Study, sid)
        if st is None:
            return None
        ev = session.execute(select(func.count(Event.id), func.max(Event.id))
                             .where(Event.study_id == sid)).one()
        al = session.execute(select(Alert.id, Alert.status).where(Alert.study_id == sid)
                             .order_by(Alert.id)).all()
        his = session.get(HisLookup, sid)
        pat = session.get(Patient, st.patient_id) if st.patient_id else None
        from ...imagequality.view import stamp as iq_stamp

        return {"at": st.updated_at, "events": list(ev), "alerts": [list(a) for a in al],
                "his": [his.status, his.fetched_at] if his else None,
                "patient": pat.updated_at if pat else None,
                "iq": iq_stamp(session, sid) if st.modality in ("DX", "CR") else None}

    def his_waiting(session) -> dict:
        """Why pending HIS lookups wait: due now, a retry later (forms come late) or history
        trickling in peak hours (one study a minute; full speed in the backfill hours)."""
        from ...db.models import HisLookup, Study
        from ...his import enrich, servers

        now = dt.datetime.now()  # the worker's clock
        active = servers.active(session)
        hours = active[0].backfill_hours if active else None
        open_hours = enrich._in_hours(hours, now)
        pend = HisLookup.status == "pending"
        later = HisLookup.next_try_at > now
        retry, next_at = session.execute(
            select(func.count(), func.min(HisLookup.next_try_at)).where(pend, later)).one()
        history = 0
        if not open_hours:
            history = session.scalar(
                select(func.count()).select_from(HisLookup)
                .join(Study, Study.id == HisLookup.study_id)
                .where(pend, ~later | HisLookup.next_try_at.is_(None),
                       (Study.study_datetime < now - enrich.RECENT)
                       | Study.study_datetime.is_(None))) or 0
        total = session.scalar(select(func.count()).select_from(HisLookup).where(pend)) or 0
        return {"due": total - retry - history, "retry": retry,
                "next_retry": next_at.isoformat(timespec="minutes") if next_at else None,
                "history": history, "backfill_hours": hours}

    def live_snapshot(topics: set[str]) -> dict:
        from ...db.models import AppSetting, HisLookup, Study
        from ...his import servers
        from ...net import nodes

        out: dict = {}
        with maker() as session:
            if "pulse" in topics:  # cheap: pages refetch their own data when it moves
                from ... import alerts as _alerts
                from ...db.models import Alert

                out["pulse"] = {"study": session.scalar(select(func.max(Study.id))),
                                "alert": session.scalar(select(func.max(Alert.id))),
                                "alerts_open": _alerts.open_count(session)}
            if "services" in topics:
                out["services"] = services_health(session)
            if "studies" in topics:
                # per modality, from the latest 2000 studies (PK scan): the newest id and the
                # last change (more images, HIS details, a new classification)
                newest: dict[str, list] = {}
                for sid, mod, upd in session.execute(
                        select(Study.id, Study.modality, Study.updated_at)
                        .order_by(Study.id.desc()).limit(2000)):
                    cur = newest.setdefault(mod or "?", [sid, upd])
                    if upd and (cur[1] is None or upd > cur[1]):
                        cur[1] = upd
                out["studies"] = newest
            for t in topics:  # "study:<id>": what an open study page shows changed
                if t.startswith("study:"):
                    out[t] = study_stamp(session, int(t[6:]))
            if "alerts" in topics:
                from ... import alerts as _alerts
                from ...db.models import Alert

                out["alerts"] = {"open": _alerts.open_count(session),
                                 "newest": session.scalar(select(func.max(Alert.id)))}
            if "dicom" in topics:
                out["dicom"] = {
                    "receiver": nodes.read_status(session, nodes.RECEIVER_KEY, stale_after=120),
                    "qr": nodes.read_status(session, nodes.QR_KEY, stale_after=nodes.QR_STALE_S)}
            if "maintenance" in topics:
                from ... import jobs as _jobs

                out["maintenance"] = {"current": _jobs.current(session, _jobs.lock_path(settings.data_dir))}
            if "his" in topics:
                row = session.get(AppSetting, servers.STATUS_KEY)
                worker = dict(row.value or {}) if row else None
                if worker and worker.get("at"):
                    age = (clock() - dt.datetime.fromisoformat(worker["at"])).total_seconds()
                    worker["stale"] = age > 600
                queue = dict(session.execute(select(HisLookup.status, func.count())
                                             .group_by(HisLookup.status)).all())
                recent = session.execute(
                    select(HisLookup, Study.accession, Study.accession_is_hashed,
                           Study.study_datetime)
                    .join(Study, Study.id == HisLookup.study_id)
                    .where(HisLookup.fetched_at.is_not(None))
                    .order_by(HisLookup.fetched_at.desc()).limit(20)).all()
                out["his"] = {"worker": worker, "queue": queue, "waiting": his_waiting(session),
                              "recent": [{
                    "study_id": lk.study_id, "status": lk.status,
                    "at": lk.fetched_at.isoformat(timespec="seconds"),
                    "study_at": when.isoformat(timespec="minutes") if when else None,
                    "accession": None if hashed else acc, "request_id": lk.request_id,
                    "score": lk.match_score, "how": (lk.detail or {}).get("type"),
                    "written": (lk.detail or {}).get("written"),
                    "next_try": lk.next_try_at.isoformat(timespec="minutes")
                    if lk.status == "pending" and lk.next_try_at else None}
                    for lk, acc, hashed, when in recent]}
        return out

    live_shared: dict[str, tuple[float, object]] = {}  # topic -> (when, value)

    def shared_snapshot(topics: set[str]) -> dict:
        """``live_snapshot``, but a topic computed less than LIVE_SHARE_S ago is reused: every
        open tab runs its own stream, and the same few queries would run for each of them
        every few seconds. (Per-study topics are not shared.)"""
        import time as _time

        now_t = _time.monotonic()
        out: dict = {}
        need = {t for t in topics if t.startswith("study:")}
        for t in topics - need:
            hit = live_shared.get(t)
            if hit and now_t - hit[0] < LIVE_SHARE_S:
                out[t] = hit[1]
            else:
                need.add(t)
        if need:
            fresh = live_snapshot(need)
            for t, v in fresh.items():
                if not t.startswith("study:"):
                    live_shared[t] = (now_t, v)
            out.update(fresh)
        return out

    def services_health(session: Session) -> list[dict]:
        """The background services, for any signed-in user: state ok | warn | alert | idle."""
        from ... import __version__
        from ...db.models import AppSetting
        from ...his import servers
        from ...net import nodes

        out = [{"key": "web", "name": "Web server", "state": "ok", "detail": f"v{__version__}"}]
        rx = nodes.read_status(session, nodes.RECEIVER_KEY, stale_after=120)
        spool = (rx or {}).get("spool") or {}
        out.append({"key": "receiver", "name": "DICOM receiver",
                    "state": "alert" if not rx or not rx["running"] else
                    "warn" if spool.get("derive_gave_up") else "ok",
                    "at": rx and rx["at"], "age_s": rx and rx["age_s"],
                    "detail": "never started" if not rx else
                    f"{rx.get('aet')} :{rx.get('port')} · {rx.get('received', 0)} received"
                    + (f" · {spool['derive_pending']} to process" if spool.get("derive_pending")
                       else "")})
        qr = nodes.read_status(session, nodes.QR_KEY, stale_after=nodes.QR_STALE_S)
        out.append({"key": "qr", "name": "PACS sync",
                    "state": "warn" if qr and qr.get("error") else
                    "ok" if qr and qr["running"] else "idle",
                    "at": qr and qr["at"], "age_s": qr and qr["age_s"],
                    "detail": _qr_detail(qr)})
        if servers.active(session):
            row = session.get(AppSetting, servers.STATUS_KEY)
            w = dict(row.value or {}) if row else {}
            age = int((clock() - dt.datetime.fromisoformat(w["at"])).total_seconds()) \
                if w.get("at") else None
            wt = his_waiting(session)
            parts = [f"{wt['due']} due" if wt["due"] else "",
                     f"{wt['retry']} retry later" if wt["retry"] else "",
                     f"{wt['history']} wait for {wt['backfill_hours']}" if wt["history"] else ""]
            waiting = " · ".join(p for p in parts if p)
            out.append({"key": "his", "name": "HIS worker",
                        "state": "alert" if w.get("error") or age is None or age > 600 else "ok",
                        "at": w.get("at"), "age_s": age,
                        "detail": w.get("error") or (waiting or "queue empty")})
        else:
            out.append({"key": "his", "name": "HIS worker", "state": "idle",
                        "detail": "no HIS server enabled"})
        from ... import backups

        b = backups.status(settings.data_dir)
        state = {"ok": "ok", "stale": "alert"}.get(b["state"], "warn")
        detail = ("no backup recorded (deploy/backup/dozimetrix-backup)"
                  if b["state"] == "never" else f"last {b['age_h']:.0f} h ago")
        if b["flags"]:  # weaker than it should be: a warning, never a 503
            state = "warn" if state == "ok" else state
            detail += " · " + ", ".join({"unencrypted": "not encrypted",
                                         "local-only": "kept on this host only"}[f]
                                        for f in b["flags"])
        out.append({"key": "backup", "name": "Backup", "state": state, "detail": detail})
        return out

    @app.get("/api/health")
    def health(session: Session = Depends(db)):
        """For an outside monitor, no sign-in: each service's state, no details. 503 when one
        is down (alert); warn and idle still answer 200."""
        from fastapi.responses import JSONResponse

        states = {s["key"]: s["state"] for s in services_health(session)}
        bad = any(v == "alert" for v in states.values())
        return JSONResponse({"ok": not bad, "services": states}, status_code=503 if bad else 200)

    def _qr_detail(qr: dict | None) -> str:
        """'2013-01-17: {…counters…}; imported {…}' -> 'at 2013-01-17'; other messages as is."""
        msg = (qr or {}).get("message") or ""
        if not msg:
            return "not run yet"
        m = re.match(r"(\d{4}-\d{2}-\d{2}):", msg)
        return f"{'at' if qr['running'] else 'last'} {m.group(1)}" if m else msg[:80]

    @app.get("/api/live")
    async def live(request: Request, topics: str = "pulse"):
        import asyncio
        import json as _json

        from starlette.concurrency import run_in_threadpool

        def who():
            with maker() as session:
                return current_user(request, session)

        user = await run_in_threadpool(who)  # 401 before the stream opens
        if len(topics) > 1024:
            raise HTTPException(400, "too many topics")
        want = {t for t in topics.split(",")
                if t in LIVE_TOPICS or re.fullmatch(r"study:\d{1,12}", t)}
        if len([t for t in want if t.startswith("study:")]) > 3:
            raise HTTPException(400, "at most 3 study topics")
        if len(want) > LIVE_MAX_TOPICS:
            raise HTTPException(400, f"at most {LIVE_MAX_TOPICS} topics")
        open_streams = app.state.live_streams
        if open_streams.get(user.id, 0) >= LIVE_MAX_STREAMS:
            raise HTTPException(429, "too many live streams open")
        uid = user.id

        def still_allowed() -> bool:
            try:
                who()
                return True
            except HTTPException:
                return False
        if "admin" not in user.role_set():
            want -= {"his", "maintenance"}  # admin-only topics

        async def stream():
            open_streams[uid] = open_streams.get(uid, 0) + 1
            try:
                async for chunk in _stream():
                    yield chunk
            finally:
                open_streams[uid] -= 1
                if open_streams[uid] <= 0:
                    open_streams.pop(uid, None)

        async def _stream():
            last: dict = {}
            quiet = elapsed = 0.0
            yield f"retry: {LIVE_RETRY_MS}\n\n"
            due_at: dict[str, float] = {}
            while True:
                now_t = elapsed
                topics_now = {t for t in want if due_at.get(t, 0.0) <= now_t}
                for t in topics_now & LIVE_TOPIC_EVERY_S.keys():
                    due_at[t] = now_t + LIVE_TOPIC_EVERY_S[t]
                snap = await run_in_threadpool(shared_snapshot, topics_now) if topics_now else {}
                for topic, value in snap.items():
                    # ages tick every second: compare without them, send them along
                    key = _json.dumps(value, sort_keys=True, default=str,
                                      separators=(",", ":"))
                    key = re.sub(r'"age_s":\d+,?', "", key)
                    if last.get(topic) != key:
                        last[topic] = key
                        quiet = 0.0
                        yield f"event: {topic}\ndata: {_json.dumps(value, default=str)}\n\n"
                if elapsed >= LIVE_MAX_S or await request.is_disconnected():
                    return  # the browser reconnects after `retry`, with a fresh state
                if elapsed and elapsed % LIVE_RECHECK_S < LIVE_EVERY_S \
                        and not await run_in_threadpool(still_allowed):
                    return  # logged out, disabled, or the password / roles changed
                await asyncio.sleep(LIVE_EVERY_S)
                quiet += LIVE_EVERY_S
                elapsed += LIVE_EVERY_S
                if quiet >= LIVE_PING_S:  # keep proxies from closing an idle stream
                    quiet = 0.0
                    yield ": ping\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/his/servers")
    def his_create(body: HisServerIn, request: Request, user: User = Depends(admin_user),
                   session: Session = Depends(db)):
        s = _his(lambda sv: sv.create(session, secret, body.model_dump(exclude_unset=True)))
        from ...his.servers import as_dict

        out = as_dict(s)
        _audit(session, request, user, "his_server.create", f"his:{s.name}",
               {k: v for k, v in out.items() if k != "last_check"})
        session.commit()
        return out

    @app.patch("/api/his/servers/{server_id}")
    def his_update(server_id: int, body: HisServerIn, request: Request,
                   user: User = Depends(admin_user), session: Session = Depends(db)):
        s, changes = _his(lambda sv: sv.update(session, secret, server_id,
                                               body.model_dump(exclude_unset=True)))
        _audit(session, request, user, "his_server.update", f"his:{s.name}", changes)
        session.commit()
        return {"id": s.id, "changes": changes}

    @app.delete("/api/his/servers/{server_id}")
    def his_delete(server_id: int, request: Request, user: User = Depends(admin_user),
                   session: Session = Depends(db)):
        d = _his(lambda sv: sv.delete(session, server_id))
        _audit(session, request, user, "his_server.delete", f"his:{d['name']}", d)
        session.commit()
        return {"deleted": d["name"]}

    @app.post("/api/his/servers/{server_id}/check")
    def his_check(server_id: int, user: User = Depends(admin_user),
                  session: Session = Depends(db)):
        res = _his(lambda sv: sv.check(session, secret, server_id))
        session.commit()
        return res

    return {
        "_qr_detail": _qr_detail,
        "his_check": his_check,
        "his_create": his_create,
        "his_delete": his_delete,
        "his_update": his_update,
        "his_waiting": his_waiting,
        "live": live,
        "live_shared": live_shared,
        "live_snapshot": live_snapshot,
        "services_health": services_health,
        "shared_snapshot": shared_snapshot,
        "study_stamp": study_stamp,
    }
