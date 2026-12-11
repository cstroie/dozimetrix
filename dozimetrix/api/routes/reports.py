"""The analysis reports (DRL trend, operators, effective dose ...) and the central survey collection."""

from __future__ import annotations

import datetime as dt

from fastapi import Body, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ... import devices as device_registry
from ... import query as querylang
from ...db.models import Study, User
from .. import data
from ..app import InstitutionNameIn, _audit  # imported when create_app() runs


def _country(session, key: str) -> None:
    """A country's own report: only under its pack (404 otherwise)."""
    from ... import pack

    try:
        pack.require(session, key)
    except pack.PackError as e:
        raise HTTPException(404, str(e)) from e


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    _exporter = h._exporter
    _file = h._file
    admin_only = h.admin_only
    admin_user = h.admin_user
    clock = h.clock
    current_user = h.current_user
    db = h.db
    secret = h.secret
    settings = h.settings

    # ------------------------------------------------------------------ central survey

    def _central(user: User) -> None:
        if not user.role_set() & {"admin", "importer"}:
            raise HTTPException(403, "the importer or admin role is required")

    def _agg(fn):
        from ... import aggregate

        try:
            return fn(aggregate)
        except aggregate.SurveyError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/survey/uploads")
    def survey_upload(request: Request, filename: str | None = None,
                      body: bytes = Body(..., media_type="text/csv"),
                      user: User = Depends(current_user), session: Session = Depends(db)):
        """A site's survey export (CSV or JSON) into the central collection."""
        _country(session, "ro")
        _central(user)
        try:
            up = _agg(lambda a: a.upload(session, body, filename=filename, user=user.username))
        except HTTPException:
            session.rollback()
            raise
        _audit(session, request, user, "survey.upload", f"{up.institution}:{up.period}",
               {"rows": up.n_rows, "rejected": up.n_rejected, "file": filename})
        session.commit()
        return {"id": up.id, "institution": up.institution, "period": up.period,
                "rows": up.n_rows, "rejected": up.n_rejected, "report": up.report}

    @app.get("/api/survey/uploads")
    def survey_uploads(user: User = Depends(current_user), session: Session = Depends(db)):
        _country(session, "ro")
        _central(user)
        return _agg(lambda a: a.uploads(session))

    @app.delete("/api/survey/uploads/{upload_id}")
    def survey_upload_delete(upload_id: int, request: Request,
                             user: User = Depends(admin_user), session: Session = Depends(db)):
        _country(session, "ro")
        out = _agg(lambda a: a.remove(session, upload_id))
        _audit(session, request, user, "survey.delete", f"upload:{upload_id}", out)
        session.commit()
        return out

    @app.put("/api/survey/institutions/{code}")
    def survey_institution(code: str, body: InstitutionNameIn, request: Request,
                           user: User = Depends(admin_user), session: Session = Depends(db)):
        _country(session, "ro")
        _agg(lambda a: a.name_institution(session, code, body.name))
        _audit(session, request, user, "survey.institution", code, {"name": body.name})
        session.commit()
        return {"code": code, "name": body.name}

    @app.get("/api/survey/national")
    def survey_national(request: Request, start: str, end: str, grid: str = "rp185",
                        estimated: bool = False, format: str = "json",
                        user: User = Depends(current_user), session: Session = Depends(db)):
        """National statistics over the uploaded exports (P75 of institution medians)."""
        _country(session, "ro")
        if format not in ("json", "xlsx"):
            raise HTTPException(400, "format is json|xlsx")
        rep = _agg(lambda a: a.national(session, start, end, grid=grid,
                                        estimated_weights=estimated))
        if format == "json":
            return rep
        _exporter(user)
        _audit(session, request, user, "report", f"survey.national:{start}..{end}",
               {"grid": grid})
        session.commit()
        from ... import aggregate

        info = {"Generat": clock().isoformat(sep=" ", timespec="seconds"),
                "De": user.display_name or user.username}
        return _file(lambda fh: aggregate.write_xlsx(rep, fh, info), "xlsx",
                     f"studiu-national-{start}-{end}", clock())

    @app.get("/api/reports/drl-trend")
    def report_drl_trend(request: Request, year: int | None = None, quarter: int | None = None,
                         quarters: int = 6, set: str = "",
                         q: str = "origin:local", format: str = "json",
                         user: User = Depends(current_user), session: Session = Depends(db)):
        _country(session, "ro")
        from ... import drl as drl_mod
        from ... import pack
        from ...reports import trend

        set = set or pack.default_set(session)

        _exporter(user)
        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 2 <= quarters <= 12:
            raise HTTPException(400, "quarter is 1..4, quarters is 2..12")
        if format not in ("json", "xlsx"):
            raise HTTPException(400, "format is json|xlsx")
        now = clock()
        conds = querylang.checked_conditions(q, now, device_registry.overrides(session))
        try:
            report = trend.build(session, conds, year, quarter, quarters, set)
        except drl_mod.DRLError as e:
            raise HTTPException(400, str(e)) from e
        _audit(session, request, user, "report", f"drl-trend:{year}Q{quarter}:{format}",
               {"q": q, "set": set, "quarters": quarters})
        session.commit()
        if format == "json":
            return report
        info = {"Generat": now.isoformat(sep=" ", timespec="seconds"),
                "De": user.display_name or user.username, "Selecție": q or "(toate)"}
        return _file(lambda fh: trend.write_xlsx(report, fh, info), "xlsx",
                     f"drl-trend-{year}-T{quarter}", now)

    @app.get("/api/reports/operators")
    def report_operators(request: Request, year: int | None = None, quarter: int | None = None,
                         quarters: int = 4, q: str = "origin:local", min_n: int = 20,
                         format: str = "json", user: User = Depends(admin_user),
                         session: Session = Depends(db)):
        """Doses per operator against the department median (exam, age group). Staff names:
        admin only, audited."""
        from ...reports import operators, trend
        from ...reports.insp1255 import quarter_range

        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8")
        if format not in ("json", "xlsx"):
            raise HTTPException(400, "format is json|xlsx")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = operators.build(session, conds, start.date(), (end - dt.timedelta(days=1)).date(),
                              max(min_n, 1))
        _audit(session, request, user, "report", f"operators:{year}Q{quarter}:{format}",
               {"q": q, "quarters": quarters})
        session.commit()
        if format == "json":
            return rep
        info = {"Generat": now.isoformat(sep=" ", timespec="seconds"),
                "De": user.display_name or user.username, "Selecție": q or "(toate)"}
        return _file(lambda fh: operators.write_xlsx(rep, fh, info), "xlsx",
                     f"operatori-{year}-T{quarter}", now)

    @app.get("/api/reports/dose-check")
    def report_dose_check(request: Request, year: int | None = None, quarter: int | None = None,
                          quarters: int = 1, q: str = "origin:local", format: str = "json",
                          user: User = Depends(current_user), session: Session = Depends(db)):
        """CT Dose Check (NEMA XR-25): notifications and alerts per protocol and room, with the
        reasons operators gave for proceeding."""
        from ...reports import dosecheck, trend
        from ...reports.insp1255 import quarter_range

        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8")
        if format not in ("json", "csv", "targets"):
            raise HTTPException(400, "format is json|csv|targets")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = {"start": start.date().isoformat(),
               "end": (end - dt.timedelta(days=1)).date().isoformat(),
               **dosecheck.build(session, conds)}
        if format == "json":
            return rep
        return _file(lambda fh: dosecheck.write_csv(rep, fh), "csv",
                     f"dose-check-{year}-T{quarter}", now)

    @app.get("/api/reports/exposure-index")
    def report_exposure_index(request: Request, year: int | None = None,
                              quarter: int | None = None, quarters: int = 1,
                              q: str = "origin:local", format: str = "json",
                              user: User = Depends(current_user),
                              session: Session = Depends(db)):
        """Deviation index (IEC 62494-1) per room and protocol, with the target EI."""
        from ...reports import exposure, trend
        from ...reports.insp1255 import quarter_range

        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8")
        if format not in ("json", "csv"):
            raise HTTPException(400, "format is json|csv")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = {"start": start.date().isoformat(),
               "end": (end - dt.timedelta(days=1)).date().isoformat(),
               **exposure.build(session, conds)}
        if format == "json":
            return rep
        if format == "targets":
            return _file(lambda fh: exposure.write_targets_csv(rep, fh), "csv",
                         f"proposed-ei-targets-{year}-T{quarter}", now)
        return _file(lambda fh: exposure.write_csv(rep, fh), "csv",
                     f"exposure-index-{year}-T{quarter}", now)

    @app.get("/api/reports/collimation")
    def report_collimation(request: Request, year: int | None = None,
                           quarter: int | None = None, quarters: int = 1,
                           q: str = "origin:local", format: str = "json",
                           user: User = Depends(current_user), session: Session = Depends(db)):
        """Radiography field area (DAP / kerma) per room against the department: tells
        over-collimation of particular exams from a DAP calibration error."""
        from ...reports import collimation, trend
        from ...reports.insp1255 import quarter_range

        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8")
        if format not in ("json", "csv"):
            raise HTTPException(400, "format is json|csv")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = {"start": start.date().isoformat(),
               "end": (end - dt.timedelta(days=1)).date().isoformat(),
               **collimation.build(session, conds)}
        if format == "json":
            return rep
        return _file(lambda fh: collimation.write_csv(rep, fh), "csv",
                     f"collimation-{year}-T{quarter}", now)

    @app.get("/api/reports/scan-length")
    def report_scan_length(request: Request, year: int | None = None,
                           quarter: int | None = None, quarters: int = 1,
                           q: str = "origin:local", ratio: float = 1.3, format: str = "json",
                           user: User = Depends(current_user), session: Session = Depends(db)):
        """CT scan length outliers per exam and age group (scans running past their region)."""
        from ...reports import scanlength, trend
        from ...reports.insp1255 import quarter_range

        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8 or not 1.0 < ratio <= 5.0:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8, ratio 1..5")
        if format not in ("json", "csv"):
            raise HTTPException(400, "format is json|csv")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = {"start": start.date().isoformat(),
               "end": (end - dt.timedelta(days=1)).date().isoformat(),
               **scanlength.build(session, conds, ratio=ratio)}
        if format == "json":
            return rep
        return _file(lambda fh: scanlength.write_csv(rep, fh), "csv",
                     f"scan-length-{year}-T{quarter}", now)

    @app.get("/api/reports/optimisation")
    def report_optimisation(request: Request, change: dt.date, days: int = 180,
                            set: str = "", q: str = "origin:local",
                            exam: str | None = None, min_n: int = 10, note: str | None = None,
                            format: str = "json", user: User = Depends(current_user),
                            session: Session = Depends(db)):
        """Doses before and after a protocol change, per exam and group, with a significance
        test, and the reviewer's image-quality note."""
        from ... import drl, pack
        from ...reports import optimisation

        set = set or pack.default_set(session)

        if format not in ("json", "csv"):
            raise HTTPException(400, "format is json|csv")
        now = clock()
        try:
            rep = optimisation.build(session, querylang.checked_conditions(q, now,
                                                                      device_registry.overrides(session)),
                                     change, days=days, set_key=set, min_n=max(min_n, 2),
                                     exam=exam, note=note)
        except drl.DRLError as e:
            raise HTTPException(400, str(e)) from None
        if format == "json":
            return rep
        return _file(lambda fh: optimisation.write_csv(rep, fh), "csv",
                     f"optimisation-{change:%Y%m%d}", now)

    @app.get("/api/reports/repeats")
    def report_repeats(request: Request, year: int | None = None, quarter: int | None = None,
                       quarters: int = 1, q: str = "origin:local", gap: float = 10.0,
                       operators: bool = False, format: str = "json",
                       user: User = Depends(current_user), session: Session = Depends(db)):
        """Possible repeats in radiography (a proxy for the reject rate) per room and exam.
        Per operator: administrators only (staff names), audited."""
        from ...reports import repeats, trend
        from ...reports.insp1255 import quarter_range

        if operators:
            admin_only(user)
        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8 or not 1 <= gap <= 120:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8, gap is 1..120 minutes")
        if format not in ("json", "csv"):
            raise HTTPException(400, "format is json|csv")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = {"start": start.date().isoformat(),
               "end": (end - dt.timedelta(days=1)).date().isoformat(),
               **repeats.build(session, conds, gap_min=gap, by_operator=operators)}
        if operators:
            _audit(session, request, user, "report", f"repeats:{year}Q{quarter}:operators",
                   {"q": q})
            session.commit()
        if format == "json":
            return rep
        return _file(lambda fh: repeats.write_csv(rep, fh), "csv",
                     f"repeats-{year}-T{quarter}", now)

    @app.get("/api/reports/effective-dose")
    def report_effective_dose(request: Request, year: int | None = None,
                              quarter: int | None = None, quarters: int = 1,
                              q: str = "origin:local", format: str = "json",
                              user: User = Depends(current_user),
                              session: Session = Depends(db)):
        """CT effective dose by the DLP method (needs the coefficients entered): per exam and
        age group, and the collective dose per room. A population-level estimate."""
        from ...reports import effective, trend
        from ...reports.insp1255 import quarter_range

        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8")
        if format not in ("json", "csv"):
            raise HTTPException(400, "format is json|csv")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = {"start": start.date().isoformat(),
               "end": (end - dt.timedelta(days=1)).date().isoformat(),
               **effective.build(session, conds)}
        if format == "json":
            return rep
        return _file(lambda fh: effective.write_csv(rep, fh), "csv",
                     f"effective-dose-{year}-T{quarter}", now)

    @app.get("/api/reports/centering")
    def report_centering(request: Request, year: int | None = None, quarter: int | None = None,
                         quarters: int = 1, q: str = "origin:local", format: str = "json",
                         user: User = Depends(current_user), session: Session = Depends(db)):
        """CT patient centering per room (needs [ingest] measure_centering; unverified)."""
        from ...reports import centering, trend
        from ...reports.insp1255 import quarter_range

        if year is None or quarter is None:
            year, quarter = trend.default_end(clock().date())
        if quarter not in (1, 2, 3, 4) or not 1 <= quarters <= 8:
            raise HTTPException(400, "quarter is 1..4, quarters is 1..8")
        if format not in ("json", "csv"):
            raise HTTPException(400, "format is json|csv")
        first = trend.quarters_back(year, quarter, quarters)[0]
        start, _ = quarter_range(*first)
        _, end = quarter_range(year, quarter)
        now = clock()
        conds = [*querylang.checked_conditions(q, now, device_registry.overrides(session)),
                 Study.study_datetime >= start, Study.study_datetime < end]
        rep = {"start": start.date().isoformat(),
               "end": (end - dt.timedelta(days=1)).date().isoformat(),
               **centering.build(session, conds)}
        if format == "json":
            return rep
        return _file(lambda fh: centering.write_csv(rep, fh), "csv",
                     f"centering-{year}-T{quarter}", now)

    @app.get("/api/reports/insp1255")
    def report_insp1255(request: Request, year: int, quarter: int, q: str = "origin:local",
                        format: str = "json", user: User = Depends(current_user),
                        session: Session = Depends(db)):
        _country(session, "ro")
        from ...reports import insp1255

        _exporter(user)
        try:
            start, end = insp1255.quarter_range(year, quarter)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if format not in ("json", "xlsx"):
            raise HTTPException(400, "format is json|xlsx")
        now = clock()
        conds = querylang.checked_conditions(q, now, device_registry.overrides(session))
        report = insp1255.build(session, conds, start, end)
        _audit(session, request, user, "report", f"insp1255:{year}Q{quarter}:{format}",
               {"q": q})
        session.commit()
        if format == "json":
            return insp1255.as_json(report)
        info = {"Generat": now.isoformat(sep=" ", timespec="seconds"),
                "De": user.display_name or user.username, "Selecție": q or "(toate)"}
        return _file(lambda fh: insp1255.write_xlsx(report, fh, info), "xlsx",
                     f"insp-1255-{year}-T{quarter}", now)

    from .. import exports as _exports

    _exports.register(app, db=db, current_user=current_user, clock=clock, file_response=_file,
                      audit=_audit, settings=settings, secret=secret)

    @app.get("/api/reports/art12")
    def report_art12(request: Request, year: int, q: str = "origin:local", format: str = "json",
                     user: User = Depends(current_user), session: Session = Depends(db)):
        """Annual DRL return (art. 12): the summary as JSON, or the zip of workbooks. The
        workbooks carry the first 7 CNP digits and the indication, so they need ``pid``."""
        _country(session, "ro")
        from ...reports import art12

        _exporter(user)
        if format not in ("json", "zip"):
            raise HTTPException(400, "format is json|zip")
        if format == "zip" and "pid" not in user.role_set():
            raise HTTPException(403, "the pid role is required: the workbooks hold patient "
                                     "identifiers")
        now = clock()
        conds = querylang.checked_conditions(q, now, device_registry.overrides(session))
        books = art12.build(session, year, conds)
        _audit(session, request, user, "report", f"art12:{year}:{format}",
               {"q": q, "pid": format == "zip"})
        session.commit()
        if format == "json":
            return {"year": year, "per_sheet": art12.PATIENTS_PER_SHEET,
                    "window": [art12.window(year)[0].date().isoformat(),
                               (art12.window(year)[1] - dt.timedelta(days=1)).date().isoformat()],
                    "workbooks": art12.summary(books)}
        info = {"Generat": now.isoformat(sep=" ", timespec="seconds"),
                "De": user.display_name or user.username, "Selecție": q or "(toate)"}
        return _file(lambda fh: art12.write_zip(books, fh, info), "zip", f"art12-{year}", now)

    @app.get("/api/reports/grid")
    def report_grid(request: Request, year: int, quarter: int, q: str = "origin:local",
                    format: str = "json", min_n: int = 10, estimated: bool = False,
                    user: User = Depends(current_user), session: Session = Depends(db)):
        """The second grid: ICRP 135 / RP 185 groups (head by age, body by weight)."""
        from ...reports import grid
        from ...reports.insp1255 import quarter_range

        _exporter(user)
        try:
            start, end = quarter_range(year, quarter)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if format not in ("json", "xlsx"):
            raise HTTPException(400, "format is json|xlsx")
        now = clock()
        conds = querylang.checked_conditions(q, now, device_registry.overrides(session))
        report = grid.build(session, conds, start, end, max(min_n, 1), estimated)
        _audit(session, request, user, "report", f"grid:{year}Q{quarter}:{format}",
               {"q": q, "estimated": estimated})
        session.commit()
        if format == "json":
            return report
        info = {"Generat": now.isoformat(sep=" ", timespec="seconds"),
                "De": user.display_name or user.username, "Selecție": q or "(toate)"}
        return _file(lambda fh: grid.write_xlsx(report, fh, info), "xlsx",
                     f"grila-icrp135-{year}-T{quarter}", now)

    @app.get("/api/lookup")
    def lookup(q: str = "", limit: int = 6, user: User = Depends(current_user),
               session: Session = Depends(db)):
        return data.lookup(session, q, min(max(limit, 1), 20))

    return {
        "_agg": _agg,
        "_central": _central,
        "_exports": _exports,
        "lookup": lookup,
        "report_art12": report_art12,
        "report_centering": report_centering,
        "report_collimation": report_collimation,
        "report_dose_check": report_dose_check,
        "report_drl_trend": report_drl_trend,
        "report_effective_dose": report_effective_dose,
        "report_exposure_index": report_exposure_index,
        "report_grid": report_grid,
        "report_insp1255": report_insp1255,
        "report_operators": report_operators,
        "report_optimisation": report_optimisation,
        "report_repeats": report_repeats,
        "report_scan_length": report_scan_length,
        "survey_institution": survey_institution,
        "survey_national": survey_national,
        "survey_upload": survey_upload,
        "survey_upload_delete": survey_upload_delete,
        "survey_uploads": survey_uploads,
    }
