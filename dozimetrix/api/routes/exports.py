"""Downloads: study lists, RDSR, the DRL dataset and summary, survey exports."""

from __future__ import annotations

import datetime as dt
import json

from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ... import devices as device_registry
from ... import query as querylang
from ...db.models import Study, User
from .. import data
from ..app import _audit  # imported when create_app() runs


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    clock = h.clock
    current_user = h.current_user
    db = h.db
    maker = h.maker
    secret = h.secret


    # ------------------------------------------------------------------ exports

    @app.get("/api/export")
    def export(request: Request, q: str = "", level: str = "study", format: str = "csv",
               pid: bool = False, user: User = Depends(current_user),
               session: Session = Depends(db)):
        import tempfile

        from ...export import lists

        roles = user.role_set()
        if not roles & {"exporter", "admin"}:
            raise HTTPException(403, "the exporter role is required")
        if pid and "pid" not in roles:
            raise HTTPException(403, "the pid role is required to export patient identifiers")
        if level not in ("study", "event") or format not in ("csv", "xlsx"):
            raise HTTPException(400, "level is study|event, format is csv|xlsx")
        now = clock()
        conds = querylang.checked_conditions(q, now, device_registry.overrides(session))
        names, physical = device_registry.device_names(session), data.physical_ids(session)
        _audit(session, request, user, "export", f"{level}:{format}",
               {"q": q, "pid": pid})
        session.commit()
        fname = f"dozimetrix-{level}s-{now:%Y%m%d-%H%M}.{format}"
        headers = {"Content-Disposition": f'attachment; filename="{fname}"',
                   "Cache-Control": "no-store"}

        def source(s):
            return lists.rows(s, conds, level, pid, device_names=names, physical=physical)

        if format == "xlsx":
            # closed by the streaming generator once the file has been sent
            tmp = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)  # noqa: SIM115
            with maker() as s:
                lists.write_xlsx(tmp, level, pid, source(s), meta=[
                    ("Exported", now.isoformat(sep=" ", timespec="seconds")),
                    ("By", user.username), ("Query", q or "(all)"), ("Level", level),
                    ("Patient identifiers", "yes" if pid else "no (pseudonyms)")])
            tmp.seek(0)

            def chunks():
                with tmp:
                    while block := tmp.read(1 << 16):
                        yield block

            return StreamingResponse(
                chunks(), headers=headers,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        def csv_stream():
            import csv
            import io

            with maker() as s:
                buf = io.StringIO()
                w = csv.writer(buf, lineterminator="\r\n")
                buf.write("\ufeff")  # BOM: Excel opens UTF-8 CSV with diacritics intact
                w.writerow([h for h, _ in lists.columns(level, pid)])
                for i, row in enumerate(source(s)):
                    w.writerow([lists._csv_value(v) for v in row])
                    if i % 500 == 499:
                        yield buf.getvalue().encode("utf-8")
                        buf.seek(0)
                        buf.truncate()
                yield buf.getvalue().encode("utf-8")

        return StreamingResponse(csv_stream(), headers=headers, media_type="text/csv")

    def _exporter(user: User) -> None:
        if not user.role_set() & {"exporter", "admin"}:
            raise HTTPException(403, "the exporter role is required")

    def _file(write, fmt: str, stem: str, now: dt.datetime):
        """Run ``write(fh)`` into a temporary file, then stream it as a download."""
        import tempfile

        media = {"csv": "text/csv", "json": "application/json", "dcm": "application/dicom",
                 "zip": "application/zip",
                 "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        # closed by the streaming generator once the file has been sent
        tmp = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)  # noqa: SIM115
        write(tmp)
        tmp.seek(0)

        def chunks():
            with tmp:
                while block := tmp.read(1 << 16):
                    yield block

        fname = f"{stem}-{now:%Y%m%d-%H%M}.{fmt}"
        return StreamingResponse(chunks(), media_type=media[fmt], headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store"})

    @app.get("/api/studies/{study_id}/rdsr")
    def study_rdsr(study_id: int, request: Request, pid: bool = False,
                   user: User = Depends(current_user), session: Session = Depends(db)):
        """The study's dose SR (IHE REM; RRDSR for NM/PET) as a download; pseudonymised unless
        pid=1 (pid role).
        A file download; sending to the PACS is POST /api/studies/{id}/pacs-sr (admin)."""
        from ...export import rdsr

        _exporter(user)
        if pid and "pid" not in user.role_set():
            raise HTTPException(403, "the pid role is required to export patient identifiers")
        st = session.get(Study, study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        if not st.events:
            raise HTTPException(400, "the study has no dose events")
        ds = rdsr.build(st, app.state.secret, identified=pid)
        _audit(session, request, user, "export", f"rdsr:study:{study_id}", {"pid": pid})
        session.commit()
        return _file(lambda fh: rdsr.write(ds, fh), "dcm", f"rdsr-{study_id}", clock())

    @app.get("/api/drl/dataset")
    def drl_dataset(request: Request, q: str = "origin:local", format: str = "xlsx",
                    user: User = Depends(current_user), session: Session = Depends(db)):
        from ...export import drl_dataset as ds

        _exporter(user)
        if format not in ("csv", "xlsx", "json"):
            raise HTTPException(400, "format is csv|xlsx|json")
        now = clock()
        conds = querylang.checked_conditions(q, now, device_registry.overrides(session))
        _audit(session, request, user, "export", f"drl-dataset:{format}", {"q": q})
        session.commit()

        def write(fh):
            with maker() as s:
                ds.write(format, fh, ds.dataset_rows(s, conds, secret), ds.metadata(q, now))

        return _file(write, format, "dozimetrix-drl-dataset", now)

    @app.get("/api/drl/summary")
    def drl_summary(request: Request, q: str = "origin:local", set: str = "",
                    min_n: int = 20, format: str = "xlsx", user: User = Depends(current_user),
                    session: Session = Depends(db)):
        from ... import drl as drl_mod
        from ... import pack
        from ...export import drl_dataset as ds

        set = set or pack.default_set(session)
        from ...export.xlsx import XlsxWriter

        _exporter(user)
        if format not in ("csv", "xlsx", "json"):
            raise HTTPException(400, "format is csv|xlsx|json")
        now = clock()
        conds = querylang.checked_conditions(q, now, device_registry.overrides(session))
        try:
            rows = ds.summary_rows(session, conds, set, max(min_n, 1))
        except drl_mod.DRLError as e:
            raise HTTPException(400, str(e)) from e
        _audit(session, request, user, "export", f"drl-summary:{format}",
               {"q": q, "set": set, "min_n": min_n})
        session.commit()
        meta = {**ds.metadata(q, now, len(rows)), "dataset": "dozimetrix-icrp135-summary",
                "reference_set": set, "min_n": min_n}

        def write(fh):
            if format == "json":
                fh.write(json.dumps({**meta, "rows": rows}, ensure_ascii=False,
                                    indent=1).encode("utf-8"))
            elif format == "csv":
                import csv
                import io

                text = io.TextIOWrapper(fh, encoding="utf-8-sig", newline="")
                w = csv.DictWriter(text, ds.SUMMARY_FIELDS, lineterminator="\r\n")
                w.writeheader()
                from ...export.lists import safe_text

                w.writerows({k: ("" if v is None else safe_text(v)) for k, v in r.items()}
                            for r in rows)
                text.flush()
                text.detach()
            else:
                with XlsxWriter(fh) as wb:
                    ws = wb.sheet("ICRP 135 summary", ds.SUMMARY_FIELDS,
                                  [9, 18, 18, 30, 10, 9, 10] + [9] * 13)
                    for r in rows:
                        ws.row([r[f] for f in ds.SUMMARY_FIELDS])
                    about = wb.sheet("About", ["Item", "Value"], [16, 90])
                    for k, v in meta.items():
                        about.row([k, v])

        return _file(write, format, "dozimetrix-icrp135-summary", now)

    @app.get("/api/survey/export")
    def survey_export(request: Request, month: str, q: str = "origin:local",
                      format: str = "csv", user: User = Depends(current_user),
                      session: Session = Depends(db)):
        from ... import pack
        from ...export import drl_dataset as ds
        from ...export import survey

        try:
            pack.require(session, "ro")
        except pack.PackError as e:
            raise HTTPException(404, str(e)) from e

        _exporter(user)
        if format not in ("csv", "xlsx", "json"):
            raise HTTPException(400, "format is csv|xlsx|json")
        try:
            start, end = survey.month_range(month)
        except ValueError as e:
            raise HTTPException(400, "month is YYYY-MM") from e
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        _audit(session, request, user, "export", f"survey:{month}:{format}", {"q": q})
        session.commit()
        meta = {**ds.metadata(q, now), "dataset": "dozimetrix-paediatric-survey",
                "version": survey.SURVEY_VERSION, "month": month,
                "plan": "MS-CNCAN-SDNP-2026-001 draft v1.0 (March 2026)"}

        def write(fh):
            with maker() as s:
                ds.write(format, fh, survey.rows(s, conds, secret), meta, survey.DICTIONARY)

        return _file(write, format, f"dozimetrix-survey-{month}", now)

    return {
        "_exporter": _exporter,
        "_file": _file,
        "drl_dataset": drl_dataset,
        "drl_summary": drl_summary,
        "export": export,
        "study_rdsr": study_rdsr,
        "survey_export": survey_export,
    }
