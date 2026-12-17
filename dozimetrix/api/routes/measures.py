"""Plan of measures, deadlines, statistics, quality, study detail, indications and size imports."""

from __future__ import annotations

from fastapi import Body, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import devices as device_registry
from ... import query as querylang
from ...db.models import Alert, Study, User
from .. import data
from ..app import (  # imported when create_app() runs
    ActionIn,
    GlandularityIn,
    IndicationIn,
    IndicationMapIn,
    PhantomIn,
    _audit,
)


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_only = h.admin_only
    admin_user = h.admin_user
    clock = h.clock
    current_user = h.current_user
    db = h.db
    rc = h.rc
    reports_user = h.reports_user
    settings = h.settings


    ACTION_STATUS = ("open", "doing", "done")

    def _action_dict(a) -> dict:
        return {"id": a.id, "year": a.year, "quarter": a.quarter, "finding": a.finding,
                "action": a.action, "owner": a.owner, "status": a.status,
                "created_by": a.created_by,
                "updated_at": a.updated_at.isoformat(timespec="minutes") if a.updated_at else None}

    @app.get("/api/actions")
    def actions_list(year: int, quarter: int, user: User = Depends(current_user),
                     session: Session = Depends(db)):
        """The quarter's plan of optimisation measures (art. 7(2))."""
        from ...db.models import OptimizationAction as A

        rows = session.scalars(select(A).where(A.year == year, A.quarter == quarter)
                               .order_by(A.id))
        return {"year": year, "quarter": quarter, "rows": [_action_dict(a) for a in rows]}

    @app.post("/api/actions")
    def actions_add(body: ActionIn, request: Request, user: User = Depends(current_user),
                    session: Session = Depends(db)):
        from ...db.models import OptimizationAction as A

        admin_only(user)
        text_ok = (body.finding or "").strip() and (body.action or "").strip()
        if body.year is None or body.quarter not in (1, 2, 3, 4) or not text_ok:
            raise HTTPException(400, "year, quarter 1..4, finding and action are required")
        if (body.status or "open") not in ACTION_STATUS:
            raise HTTPException(400, "status is open|doing|done")
        a = A(year=body.year, quarter=body.quarter, finding=body.finding.strip()[:1000],
              action=body.action.strip()[:1000], owner=(body.owner or "").strip()[:120] or None,
              status=body.status or "open", created_by=user.username)
        session.add(a)
        session.flush()
        _audit(session, request, user, "action.add", f"action:{a.id}",
               {"period": f"{a.year}Q{a.quarter}"})
        session.commit()
        return _action_dict(a)

    @app.put("/api/actions/{action_id}")
    def actions_edit(action_id: int, body: ActionIn, request: Request,
                     user: User = Depends(current_user), session: Session = Depends(db)):
        from ...db.models import OptimizationAction as A

        admin_only(user)
        a = session.get(A, action_id)
        if a is None:
            raise HTTPException(404, "action not found")
        if body.status is not None and body.status not in ACTION_STATUS:
            raise HTTPException(400, "status is open|doing|done")
        changed = {}
        for k in ("finding", "action", "owner", "status"):
            v = getattr(body, k)
            if v is not None and v.strip() != (getattr(a, k) or ""):
                changed[k] = v.strip()[:1000]
                setattr(a, k, v.strip()[:1000] or None)
        if not a.finding or not a.action:
            raise HTTPException(400, "finding and action cannot be empty")
        _audit(session, request, user, "action.edit", f"action:{a.id}", changed)
        session.commit()
        return _action_dict(a)

    @app.delete("/api/actions/{action_id}")
    def actions_delete(action_id: int, request: Request, user: User = Depends(current_user),
                       session: Session = Depends(db)):
        from ...db.models import OptimizationAction as A

        admin_only(user)
        a = session.get(A, action_id)
        if a is None:
            raise HTTPException(404, "action not found")
        _audit(session, request, user, "action.delete", f"action:{a.id}",
               {"period": f"{a.year}Q{a.quarter}", "action": a.action[:120]})
        session.delete(a)
        session.commit()
        return {"deleted": action_id}

    @app.post("/api/deadlines/{deadline_id}/done")
    def deadline_done(deadline_id: str, request: Request, user: User = Depends(current_user),
                      session: Session = Depends(db)):
        """Mark a reporting deadline as sent: only a person knows that (nothing is sent)."""
        from ... import deadlines
        from ...db.models import AppSetting

        admin_only(user)
        from ... import pack as _pack
        from ... import population as _population
        from ...specs import loader as _loader

        known = {d["id"] for d in deadlines.upcoming(
            clock().date(), (), list(_loader.discover(settings.specs_dir, _pack.active(session).key,
                                  _population.has_children(session))
                 .specs.values()))}
        known |= {d["id"] for d in deadlines.drl_reviews(session, clock().date())}
        if deadline_id not in known:
            raise HTTPException(404, "no such deadline in its window")
        row = session.get(AppSetting, deadlines.DONE_KEY) or AppSetting(key=deadlines.DONE_KEY)
        row.value = sorted({*(row.value or []), deadline_id})
        session.add(row)
        _audit(session, request, user, "deadline.done", deadline_id)
        session.commit()
        return {"done": deadline_id}

    @app.put("/api/studies/{study_id}/glandularity")
    def study_glandularity(study_id: int, body: GlandularityIn, request: Request,
                           user: User = Depends(admin_user), session: Session = Depends(db)):
        """The breast glandularity of a mammography study, typed in (DICOM does not carry it)."""
        st = session.get(Study, study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        if st.modality != "MG":
            raise HTTPException(400, "glandularity is for mammography studies")
        if body.percent is not None and not 0 <= body.percent <= 100:
            raise HTTPException(400, "percent is 0..100")
        before = st.glandularity_pct
        st.glandularity_pct = body.percent
        _audit(session, request, user, "glandularity", f"study:{study_id}",
               {"from": before, "to": body.percent})
        session.commit()
        return {"study_id": study_id, "glandularity_pct": st.glandularity_pct}

    @app.put("/api/studies/{study_id}/phantom")
    def study_phantom(study_id: int, body: PhantomIn, request: Request,
                      user: User = Depends(admin_user), session: Session = Depends(db)):
        """Mark a study as a test or phantom one (or not): ``null`` follows the patient's flag
        again. A test study is left out of lists, statistics and DRLs and raises no alerts: its
        open alerts are acknowledged; a study that stops being one gets them back open (those
        acknowledged by the marking, not by a person) and is checked again."""
        from ... import alerts

        st = session.get(Study, study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        was, before = data.test_state(st, st.patient)["is"], st.is_test
        st.is_test = body.phantom
        session.flush()
        now = data.test_state(st, st.patient)["is"]
        stats = {"acknowledged": 0, "reopened": 0, "new_alerts": 0}
        if now and not was:
            ids = list(session.scalars(select(Alert.id).where(
                Alert.study_id == study_id, Alert.status == "open")))
            stats["acknowledged"] = alerts.acknowledge(session, ids, user.username,
                                                       alerts.TEST_STUDY_ACK, clock())
        elif was and not now:  # undo what marking did, then check it as any study
            stats["reopened"] = alerts.reopen_test_acks(session, study_id)
            stats["new_alerts"] = alerts.evaluate(session, [study_id])["new"]
        _audit(session, request, user, "study.phantom", f"study:{study_id}",
               {"from": before, "to": body.phantom, "test": now, **stats})
        session.commit()
        return {"study_id": study_id, "test_state": data.test_state(st, st.patient), **stats}

    @app.put("/api/patients/{pseudo}/dispute")
    def patient_dispute(pseudo: str, request: Request, body: dict = Body(...),  # noqa: B008
                        user: User = Depends(admin_user), session: Session = Depends(db)):
        """Open (``{"note": ...}``) or close (``{"note": null}``) a dispute over a patient's
        data: GDPR Art. 16 / 18 (disputes.py)."""
        from ... import disputes
        from ...db.models import Patient

        p = session.scalar(select(Patient).filter_by(pseudo_id=pseudo.upper()))
        if p is None:
            raise HTTPException(404, "patient not found")
        note = body.get("note")
        try:
            n = (disputes.set_dispute(session, p, note) if note is not None
                 else disputes.clear_dispute(session, p))
        except disputes.DisputeError as e:
            raise HTTPException(400, str(e)) from e
        _audit(session, request, user, "patient.dispute", f"patient:{p.pseudo_id}",
               {"open": note is not None, "studies": n})  # the note may hold personal data
        session.commit()
        return {"pseudo_id": p.pseudo_id, "open": note is not None, "studies": n}

    @app.get("/api/patients/disputed")
    def patients_disputed(user: User = Depends(admin_user), session: Session = Depends(db)):
        from ... import disputes

        return {"patients": disputes.listing(session)}

    @app.put("/api/studies/{study_id}/indication")
    def study_indication(study_id: int, body: IndicationIn, request: Request,
                         user: User = Depends(admin_user), session: Session = Depends(db)):
        """Code one study by hand (``code`` null: back to automatic matching)."""
        from ... import indications

        if session.get(Study, study_id) is None:
            raise HTTPException(404, "study not found")
        code = _indication_code(session, body.code)
        indications.set_study(session, study_id, code)
        _audit(session, request, user, "indication.study", f"study:{study_id}",
               {"code": body.code})
        session.commit()
        return indications.of_study(session, study_id)

    def _indication_code(session: Session, code: str | None):
        from ...db.models import Code, CodeSystem
        from ...indications import SYSTEM

        if code is None:
            return None
        c = session.scalar(select(Code).join(CodeSystem).where(
            CodeSystem.key == SYSTEM, Code.code == code))
        if c is None:
            raise HTTPException(400, f"unknown indication code {code!r}")
        return c

    @app.get("/api/indications/review")
    def indications_review(limit: int = 200, user: User = Depends(admin_user),
                           session: Session = Depends(db)):
        from ... import indications

        return indications.review(session, min(max(limit, 1), 1000))

    @app.get("/api/indications/registry")
    def indications_registry(user: User = Depends(current_user), session: Session = Depends(db)):
        """Every indication code with its studies per status (Indication codes page)."""
        from ... import indications

        return indications.registry(session)

    @app.get("/api/indications/audit")
    def indications_audit(user: User = Depends(admin_user), session: Session = Depends(db)):
        """Every text that got an indication code (Indication audit page)."""
        from ... import indications

        return indications.audit(session)

    @app.put("/api/indications/mappings")
    def indications_decide(body: IndicationMapIn, request: Request,
                           user: User = Depends(admin_user), session: Session = Depends(db)):
        """One text -> one code for every study with it (``code`` null removes it)."""
        from ... import indications

        code = _indication_code(session, body.code)
        indications.set_mapping(session, body.text, code)
        ids = indications.studies_with_text(session, body.text)
        stats = indications.update(session, ids)
        _audit(session, request, user, "indication.decide", body.text[:120],
               {"code": body.code, "studies": len(ids)})
        session.commit()
        return {"studies": len(ids), "coded": dict(stats)}

    @app.post("/api/studies/{study_id}/his")
    def study_his_requery(study_id: int, request: Request, user: User = Depends(admin_user),
                          session: Session = Depends(db)):
        from ...his import enrich

        if session.get(Study, study_id) is None:
            raise HTTPException(404, "study not found")
        enrich.enqueue(session, [study_id], reset=True)
        _audit(session, request, user, "his.requery", f"study:{study_id}", None)
        session.commit()
        return data.his_summary(session, study_id)

    @app.post("/api/studies/{study_id}/reanalyze")
    def study_reanalyze(study_id: int, request: Request, user: User = Depends(admin_user),
                        session: Session = Depends(db)):
        """Classify and derive this study again from its stored events (nothing is fetched)."""
        from ... import maintenance

        if session.get(Study, study_id) is None:
            raise HTTPException(404, "study not found")
        out = maintenance.reanalyze_studies(session, [study_id])
        _audit(session, request, user, "study.reanalyze", f"study:{study_id}", out)
        session.commit()
        return out

    @app.post("/api/studies/{study_id}/pacs-sr")
    def study_pacs_sr(study_id: int, request: Request, user: User = Depends(admin_user),
                      session: Session = Depends(db)):
        """Send the study's dose SR and summary SR to the PACS (header-only studies; see
        net/pacs_sr.py). The objects carry the patient's identifiers: admin only, audited."""
        from ...net import nodes, pacs_sr

        st = session.get(Study, study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        node, _mods = nodes.qr_node(session, settings)
        if node is None:
            raise HTTPException(400, "no PACS node is configured")
        page = data.study_page(session, study_id, settings.data_dir)
        try:
            out = pacs_sr.send(session, st, app.state.secret, node, node.aet, page,
                               user.username, clock())
        except pacs_sr.SendRefused as e:
            raise HTTPException(409, str(e)) from e
        except (ConnectionError, RuntimeError, OSError) as e:
            raise HTTPException(502, f"PACS: {e}") from e
        _audit(session, request, user, "pacs.send_sr", f"study:{study_id}",
               {"node": node.aet, "sent": out.sent, "unchanged": out.unchanged})
        session.commit()
        return {"sent": out.sent, "unchanged": out.unchanged,
                **pacs_sr.status(session, st, node.aet, clock())}

    @app.post("/api/studies/{study_id}/refetch", status_code=202)
    def study_refetch(study_id: int, request: Request, user: User = Depends(admin_user),
                      session: Session = Depends(db)):
        """Forget this study and retrieve it from the PACS again, in a detached process (the
        study is gone until the retrieval has imported it again)."""
        import subprocess
        import sys

        if session.get(Study, study_id) is None:
            raise HTTPException(404, "study not found")
        cmd = [sys.executable, "-m", "dozimetrix.cli"]
        if settings.source:
            cmd += ["--config", str(settings.source)]
        cmd += ["study-refetch", str(study_id), f"--by={user.username}"]
        if not settings.source:
            cmd += ["--url", settings.database_url]
        logfile = settings.data_dir / "jobs.log"
        logfile.parent.mkdir(parents=True, exist_ok=True)
        _audit(session, request, user, "study.refetch.queued", f"study:{study_id}", None)
        session.commit()
        with open(logfile, "ab") as out:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                             stderr=subprocess.STDOUT, start_new_session=True)
        return {"queued": True}

    @app.post("/api/studies/{study_id}/image-quality", status_code=202)
    def study_image_quality(study_id: int, request: Request, user: User = Depends(admin_user),
                            session: Session = Depends(db)):
        """Score the image quality of this study's DX/CR images now, in a detached process:
        from the cache, else fetched from the PACS (imagequality/runner.py)."""
        import datetime as dt

        from ...db.models import IqRequest
        from ...imagequality import runner

        st = session.get(Study, study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        if st.modality not in ("DX", "CR"):
            raise HTTPException(400, "image quality is scored for DX and CR studies only")
        recent = dt.datetime.now() - dt.timedelta(minutes=10)
        busy = session.scalar(select(IqRequest.id).where(
            IqRequest.study_id == study_id,
            ((IqRequest.status == "running") & (IqRequest.claimed_at >= recent))
            | ((IqRequest.status == "pending") & (IqRequest.source == "user"))))
        if busy is not None:
            raise HTTPException(409, "this study is already being evaluated")
        session.add(IqRequest(study_id=study_id, source="user", status="pending",
                              requested_by=user.username))
        _audit(session, request, user, "study.iq.queued", f"study:{study_id}", None)
        session.commit()
        if not runner.busy(settings):
            runner.spawn(settings, ["--pending"])
        # else the running scorer takes it next (it loops until nothing is ready)
        return {"queued": True}

    @app.get("/api/studies/{study_id}/image-quality/{iq_id}/preview.png")
    def study_image_quality_preview(study_id: int, iq_id: int,
                                    user: User = Depends(current_user),
                                    session: Session = Depends(db)):
        """The image's preview with the measured regions marked, while it is cached (a day).
        The image may carry burned-in identifiers: users with the pid, reader or admin role only."""
        from fastapi.responses import FileResponse

        from ...imagequality.view import preview_path

        if not user.role_set() & {"pid", "reader", "admin"}:
            raise HTTPException(403, "the image is shown to users with the pid or reader role")
        p = preview_path(session, study_id, iq_id, settings.data_dir)
        if p is None:
            raise HTTPException(404, "not in the image cache (kept one day)")
        return FileResponse(p, media_type="image/png",
                            headers={"Cache-Control": "no-store, private"})

    @app.post("/api/import/sizes")
    def import_sizes(request: Request, apply: bool = False,
                     body: bytes = Body(..., media_type="text/csv"),
                     user: User = Depends(admin_user), session: Session = Depends(db)):
        """Weight / height CSV (raw body). Dry run unless ?apply=1; see sizes_import."""
        from ... import sizes_import

        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = body.decode("cp1250")
        try:
            res = sizes_import.run(session, text, apply=apply)
        except sizes_import.RowError as e:
            session.rollback()
            raise HTTPException(400, str(e)) from e
        if apply:
            _audit(session, request, user, "sizes.import", "csv", res["counts"])
            session.commit()
        else:
            session.rollback()
        return res

    @app.get("/api/studies/{study_id}/skin")
    def study_skin(study_id: int, user: User = Depends(current_user),
                   session: Session = Depends(db)):
        from ... import skindose

        r = skindose.for_study(session, study_id)
        if r is None:
            raise HTTPException(404, "study not found")
        return r

    @app.get("/api/quality")
    def quality_report(q: str = "origin:local date:90d", limit: int = 200,
                       user: User = Depends(reports_user), session: Session = Depends(db)):
        from ... import quality

        def compute():
            conds = querylang.checked_conditions(q, clock(), device_registry.overrides(session))
            out = quality.run(session, conds, min(max(limit, 1), 1000),
                              names=device_registry.device_names(session), physical=data.physical_ids(session))
            out["q"] = q
            return out

        return rc.get(session, "quality", (q, limit), compute)

    @app.post("/api/studies/{study_id}/identify")
    def identify(study_id: int, request: Request, user: User = Depends(current_user),
                 session: Session = Depends(db)):
        if "pid" not in user.role_set():
            raise HTTPException(403, "the pid role is required to see patient identifiers")
        out = data.identify(session, study_id)
        if out is None:
            raise HTTPException(404, "study not found")
        _audit(session, request, user, "identify", f"study:{study_id}")
        session.commit()
        return out

    @app.get("/api/studies/{study_id}/dose-statement")
    def dose_statement(study_id: int, request: Request, user: User = Depends(current_user),
                       session: Session = Depends(db)):
        """The written dose information of art. 4. It names the patient: pid role, audited."""
        if "pid" not in user.role_set():
            raise HTTPException(403, "the pid role is required to see patient identifiers")
        out = data.dose_statement(session, study_id)
        if out is None:
            raise HTTPException(404, "study not found")
        _audit(session, request, user, "identify", f"dose-statement:study:{study_id}")
        session.commit()
        return out

    @app.get("/api/stats")
    def stats(q: str = "", metric: str = "dlp_total", by: str = "exam",
              system: str | None = None, exam: str | None = None,
              age_scheme: str = "", weight_scheme: str = "ext-body-weight",
              bins: int = 0, min_n: int = 1, user: User = Depends(current_user),
              session: Session = Depends(db)):
        from ... import population
        from ... import stats as st

        age_scheme = age_scheme or population.age_scheme(session)
        try:
            return rc.get(session, "stats", (q, metric, by, system, exam, age_scheme, weight_scheme,
                                             bins, min_n),
                          lambda: data.stats(session, q, clock(), metric, by, system, exam,
                                             age_scheme, weight_scheme, min(max(bins, 0), 100),
                                             max(min_n, 1)))
        except st.StatsError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/charts/size-bands")
    def size_bands(device: str, kind: str = "weight", other: str = "hide", q: str = "",
                   user: User = Depends(current_user), session: Session = Depends(db)):
        """``device``: one device id, or several separated by commas."""
        try:
            ids = [int(x) for x in device.split(",") if x.strip()]
        except ValueError as e:
            raise HTTPException(400, "device must be an id or a comma-separated list of ids") from e
        try:
            return rc.get(session, "size-bands", (q, tuple(ids), kind, other),
                          lambda: data.size_bands(session, q, clock(), ids, kind, other))
        except querylang.QueryError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/stats/ct/acquisitions")
    def ct_acquisitions(q: str = "", user: User = Depends(current_user),
                        session: Session = Depends(db)):
        return rc.get(session, "ct-acquisitions", (q,), lambda: data.ct_acquisitions(session, q, clock()))

    @app.get("/api/stats/{group}/rows")
    def group_rows(group: str, q: str = "", user: User = Depends(current_user),
                   session: Session = Depends(db)):
        return rc.get(session, "group-rows", (group, q), lambda: data.group_rows(session, q, clock(), group))

    return {
        "ACTION_STATUS": ACTION_STATUS,
        "_action_dict": _action_dict,
        "_indication_code": _indication_code,
        "actions_add": actions_add,
        "actions_delete": actions_delete,
        "actions_edit": actions_edit,
        "actions_list": actions_list,
        "ct_acquisitions": ct_acquisitions,
        "deadline_done": deadline_done,
        "dose_statement": dose_statement,
        "group_rows": group_rows,
        "identify": identify,
        "import_sizes": import_sizes,
        "indications_audit": indications_audit,
        "indications_decide": indications_decide,
        "indications_registry": indications_registry,
        "indications_review": indications_review,
        "quality_report": quality_report,
        "size_bands": size_bands,
        "stats": stats,
        "study_glandularity": study_glandularity,
        "study_his_requery": study_his_requery,
        "study_indication": study_indication,
        "study_reanalyze": study_reanalyze,
        "study_refetch": study_refetch,
        "study_skin": study_skin,
    }
