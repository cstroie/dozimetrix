"""Site settings and the maintenance jobs started from the web."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ...db.models import User
from ..app import JobIn, PackIn, SettingsIn, _audit  # imported when create_app() runs


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_user = h.admin_user
    db = h.db
    first_run = h.first_run
    settings = h.settings


    # ------------------------------------------------------------ site settings

    @app.get("/api/maintenance")
    def maintenance_info(user: User = Depends(admin_user), session: Session = Depends(db)):
        from ... import jobs

        return jobs.overview(session, jobs.lock_path(settings.data_dir))

    @app.post("/api/maintenance/{name}")
    def maintenance_start(name: str, body: JobIn, request: Request,
                          user: User = Depends(admin_user), session: Session = Depends(db)):
        from ... import jobs

        if name not in jobs.JOBS:
            raise HTTPException(404, "unknown job")
        days = body.days if jobs.JOBS[name]["days"] else None
        try:
            state = jobs.start(settings, session, name, days, user.username)
        except jobs.Busy as e:
            raise HTTPException(409, str(e)) from e
        _audit(session, request, user, "maintenance.start", name, {"days": days})
        session.commit()
        return state

    @app.get("/api/settings")
    def site_settings(user: User = Depends(admin_user), session: Session = Depends(db)):
        from sqlalchemy.engine import make_url

        from ... import __version__, siteconf
        from ...db.models import AppSetting
        from ...setup import SITE_KEY

        site = dict((session.get(AppSetting, SITE_KEY) or AppSetting(key=SITE_KEY)).value or {})
        ui = siteconf.stored(session)
        toml_url = (settings.notify or {}).get("base_url")
        url = make_url(settings.database_url)
        return {
            "site": {"name": site.get("name"), "code": site.get("code")},
            "base_url": {"value": ui.get("base_url") or toml_url,
                         "source": "ui" if ui.get("base_url") else ("toml" if toml_url else None)},
            "spool_retention_days": {
                "value": ui.get("spool_retention_days", settings.spool_retention_days),
                "source": "ui" if "spool_retention_days" in ui else "toml",
                "toml": settings.spool_retention_days},
            # read-only: set in dozimetrix.toml, a change needs a restart
            "deployment": {
                "version": __version__,
                "config_file": str(settings.source) if settings.source else None,
                "database": {"driver": url.drivername, "host": url.host, "name": url.database},
                "dicom": {"aet": settings.dicom_aet, "port": settings.dicom_port,
                          "bind": settings.dicom_bind,
                          "allowed_aets": settings.dicom_allowed_aets},
                "web": {"listen": f"{settings.web_host}:{settings.web_port}",
                        "trusted_proxies": settings.web_trusted_proxies,
                        "allowed_hosts": settings.web_allowed_hosts,
                        "secure_cookies": settings.secure_cookies,
                        "session_hours": settings.session_hours,
                        "max_upload_mb": settings.max_upload_mb},
                "paths": {"data_dir": str(settings.data_dir), "spool_dir": str(settings.spool_dir),
                          "secret_file": str(settings.secret_file),
                          "specs_dir": str(settings.specs_dir),
                          "plugins_dir": str(settings.plugins_dir)},
            },
        }

    @app.put("/api/settings")
    def site_settings_put(body: SettingsIn, request: Request, user: User = Depends(admin_user),
                          session: Session = Depends(db)):
        from ... import siteconf
        from ...setup import SITE_KEY, SetupError

        patch = body.model_dump(exclude_unset=True)
        changes = {}
        try:
            if "name" in patch or "code" in patch:
                from ...db.models import AppSetting

                cur = dict((session.get(AppSetting, SITE_KEY) or AppSetting(key=SITE_KEY)).value
                           or {})
                new = first_run.save_site(session, {"name": patch.get("name", cur.get("name")),
                                                    "code": patch.get("code", cur.get("code"))})
                changes.update({k: {"from": cur.get(k), "to": new[k]}
                                for k in ("name", "code") if cur.get(k) != new[k]})
            changes.update(siteconf.save(session, siteconf.clean(patch)))
        except (SetupError, siteconf.SiteConfError) as e:
            session.rollback()
            raise HTTPException(400, str(e)) from e
        _audit(session, request, user, "settings.update", "site", changes)
        session.commit()
        return {"changes": changes}

    # ------------------------------------------------------------ country pack, population

    def _pack_state(session: Session) -> dict:
        from ... import pack, population

        p = pack.active(session)
        return {"active": p.public(),
                "packs": [{"key": k, "name": v.name, "name_en": v.name_en, "country": v.country}
                          for k, v in pack.available().items()],
                "population": population.get(session),
                "populations": list(population.CHOICES),
                "children": population.has_children(session),
                "age_scheme": population.age_scheme(session)}

    @app.get("/api/pack")
    def pack_info(user: User = Depends(h.current_user), session: Session = Depends(db)):
        """What every page needs to know: which country's references and reports apply, and
        whether the site examines children."""
        return _pack_state(session)

    @app.put("/api/pack")
    def pack_put(body: PackIn, request: Request, user: User = Depends(admin_user),
                 session: Session = Depends(db)):
        from ... import pack, population

        before = _pack_state(session)
        try:
            if body.pack is not None:
                pack.set_active(session, body.pack)
            if body.population is not None:
                population.set_(session, body.population)
        except (KeyError, ValueError) as e:
            session.rollback()
            raise HTTPException(400, str(e).strip("'\"")) from e
        after = _pack_state(session)
        changes = {k: {"from": before[k2], "to": after[k2]}
                   for k, k2 in (("pack", "active"), ("population", "population"))
                   if before[k2] != after[k2]}
        if "pack" in changes:
            changes["pack"] = {"from": before["active"]["key"], "to": after["active"]["key"]}
        _audit(session, request, user, "settings.pack", "site", changes)
        session.commit()
        return {"changes": changes, **after}

    return {
        "maintenance_info": maintenance_info,
        "pack_info": pack_info,
        "pack_put": pack_put,
        "maintenance_start": maintenance_start,
        "site_settings": site_settings,
        "site_settings_put": site_settings_put,
    }
