"""Alert rules (list, create, edit, metrics) and the notification channels (email, ntfy)."""

from __future__ import annotations

import re

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...alerts import WINDOW_KINDS
from ...db.models import User
from ..app import RULE_KINDS, NotifyIn, NotifyTestIn, RuleIn, RulePatch, _audit  # imported when create_app() runs


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    _rule_dict = h._rule_dict
    admin_user = h.admin_user
    clock = h.clock
    current_user = h.current_user
    db = h.db
    secret = h.secret
    settings = h.settings


    # ------------------------------------------------------------ notification channels

    def _notify_stored(session: Session) -> dict:
        from ...db.models import AppSetting
        from ...notify import SETTINGS_KEY

        row = session.get(AppSetting, SETTINGS_KEY)
        return dict(row.value or {}) if row else {}

    @app.get("/api/notify")
    def notify_get(user: User = Depends(admin_user), session: Session = Depends(db)):
        from datetime import timedelta

        from ...db.models import Alert, AlertRule
        from ...notify import UI_FIELDS, load_settings

        stored, toml = _notify_stored(session), settings.notify or {}
        cfg = load_settings(session, toml, secret)
        fields = {k: {"value": getattr(cfg, k),
                      "source": "ui" if k in stored else ("toml" if k in toml else None)}
                  for k in UI_FIELDS}
        since = clock() - timedelta(hours=24)
        count = lambda *w: session.scalar(  # noqa: E731
            select(func.count()).select_from(Alert).join(AlertRule, AlertRule.id == Alert.rule_id)
            .where(AlertRule.notify.is_(True), *w))
        last = session.scalars(
            select(Alert.notify_error).where(Alert.notify_error.like("failed%"))
            .order_by(Alert.id.desc()).limit(1)).first()
        return {
            "fields": fields, "channels": cfg.channels,
            "smtp_password_set": bool(cfg.smtp_password or cfg.smtp_password_file),
            "ntfy_token_set": bool(cfg.ntfy_token or cfg.ntfy_token_file),
            "status": {
                "waiting": count(Alert.notified_at.is_(None)),
                "sent_24h": count(Alert.notified_at >= since, Alert.notified_channels.is_not(None)),
                "failed": count(Alert.notify_error.like("failed%")),
                "last_error": last,
            },
        }

    @app.put("/api/notify")
    def notify_put(body: NotifyIn, request: Request, user: User = Depends(admin_user),
                   session: Session = Depends(db)):
        from ...db.models import AppSetting
        from ...notify import SECRET_FIELDS, SETTINGS_KEY, UI_FIELDS

        patch = body.model_dump(exclude_unset=True)
        addr = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
        v = (patch.get("ntfy_url") or "").strip()
        if v and not re.match(r"^https?://[^\s/]+", v):
            raise HTTPException(400, "ntfy_url must be an http:// or https:// URL")
        if patch.get("smtp_port") is not None and not 1 <= patch["smtp_port"] <= 65535:
            raise HTTPException(400, "smtp_port is 1-65535")
        if patch.get("email_to") is not None:
            patch["email_to"] = [a.strip() for a in patch["email_to"] if a.strip()]
            if not all(addr.match(a) for a in patch["email_to"]):
                raise HTTPException(400, "email_to has an address that is not valid")
        if patch.get("email_from") and not addr.match(patch["email_from"].strip()):
            raise HTTPException(400, "email_from is not a valid address")
        stored = _notify_stored(session)
        before, changes = dict(stored), {}
        for k in UI_FIELDS:
            if k not in patch:
                continue
            v = patch[k]
            if isinstance(v, str):
                v = v.strip()
            if v in (None, "", []):
                stored.pop(k, None)  # back to the toml value
            else:
                stored[k] = v
            if before.get(k) != stored.get(k):
                changes[k] = {"from": before.get(k), "to": stored.get(k)}
        from ... import secretbox

        for attr, col in SECRET_FIELDS.items():
            if patch.get(f"clear_{attr}"):
                if stored.pop(col, None):
                    changes[attr] = "cleared"
            elif patch.get(attr):
                stored[col] = secretbox.seal(secret, patch[attr])
                changes[attr] = "set"  # never the value, here or in the audit log
        row = session.get(AppSetting, SETTINGS_KEY) or AppSetting(key=SETTINGS_KEY)
        row.value = stored
        session.merge(row)
        _audit(session, request, user, "notify.update", "notify", changes)
        session.commit()
        return {"changes": changes}

    @app.post("/api/notify/test")
    def notify_test(body: NotifyTestIn, request: Request, user: User = Depends(admin_user),
                    session: Session = Depends(db)):
        from ... import notify

        if body.channel not in notify.SENDERS:
            raise HTTPException(400, "channel is email|ntfy")
        cfg = notify.load_settings(session, settings.notify, secret)
        try:
            notify.send_test(cfg, body.channel, getattr(app.state, "notify_senders", None))
            ok, err = True, None
        except Exception as exc:  # noqa: BLE001 – the admin needs to read why
            ok, err = False, f"{type(exc).__name__}: {exc}"[:300]
        _audit(session, request, user, "notify.test", body.channel, {"ok": ok, "error": err})
        session.commit()
        return {"ok": ok, "error": err}

    @app.get("/api/alert-rules/metrics")
    def alert_rule_metrics(user: User = Depends(current_user)):
        """The metrics a new rule can watch (the form offers these)."""
        from ...stats import METRICS

        return [{"key": k, "label": m.label, "unit": m.unit, "level": m.level}
                for k, m in METRICS.items()]

    def _rule_name(raw: str | None) -> str:
        name = (raw or "").strip()
        if not name or len(name) > 255:
            raise HTTPException(400, "a name of 1-255 characters is required")
        if any(ord(c) < 32 or ord(c) == 127 for c in name):  # it goes into message headers
            raise HTTPException(400, "the name cannot contain control characters or line breaks")
        return name

    @app.post("/api/alert-rules")
    def alert_rule_create(body: RuleIn, request: Request, user: User = Depends(admin_user),
                          session: Session = Depends(db)):
        from ...db.models import AlertRule
        from ...seeds.loader import _toml
        from ...stats import METRICS

        name = _rule_name(body.name)
        if body.kind not in RULE_KINDS:
            raise HTTPException(400, f"kind is {'|'.join(RULE_KINDS)}")
        if body.severity not in ("warn", "alert"):
            raise HTTPException(400, "severity is warn|alert")
        modality = None
        if body.modality and body.modality.strip():
            from ...modality_profiles import PROFILES

            # a group stands for its modalities (DX = DX and CR, as everywhere else); a code
            # no group knows would make a rule that never fires
            known = {m: [m] for p in PROFILES for m in p["modalities"]}
            known.update({p["code"]: p["modalities"] for p in PROFILES})
            parts = [m.strip().upper() for m in body.modality.split(",") if m.strip()]
            bad = [m for m in parts if m not in known]
            if not parts or bad:
                every = ", ".join(sorted({m for v in known.values() for m in v}))
                raise HTTPException(400, f"unknown modality {', '.join(bad) or body.modality!r}:"
                                         f" use {every}")
            modality = ",".join(dict.fromkeys(m for x in parts for m in known[x]))
        if body.max_age_days is not None and not 1 <= body.max_age_days <= 3650:
            raise HTTPException(400, "the age limit must be positive")
        if body.region:
            from ...ctdose import REGIONS

            if body.region not in REGIONS:
                raise HTTPException(400, f"region is one of {', '.join(REGIONS)}")
        metric = unit = None
        if body.kind in ("threshold", "cumulative"):
            m = METRICS.get(body.metric or "")
            if m is None:
                raise HTTPException(400, "choose a metric")
            if body.kind == "cumulative" and m.level != "study":
                raise HTTPException(400, "a cumulative rule needs a per-study metric")
            metric, unit = body.metric, m.unit
        elif body.metric:
            raise HTTPException(400, f"a {body.kind} rule has no metric")
        if body.kind == "pregnant":
            threshold = 0.0
        else:
            if body.threshold is None or body.threshold <= 0:
                raise HTTPException(400, "the threshold must be greater than zero")
            threshold = body.threshold
        if body.kind in WINDOW_KINDS:
            if body.window_days is None or body.window_days < 1:
                raise HTTPException(400, "a window of at least 1 day is required")
        elif body.window_days is not None:
            raise HTTPException(400, f"a {body.kind} rule has no window")
        base = (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "rule")[:56]
        taken = set(session.scalars(select(AlertRule.key)))
        key, n = base, 1
        while key in taken or key in {r["key"] for r in _toml("alert_rules.toml")["rule"]}:
            n += 1
            key = f"{base}-{n}"
        r = AlertRule(key=key, name=name, enabled=True, kind=body.kind, modality=modality,
                      metric=metric, threshold=threshold, unit=unit,
                      window_days=body.window_days, max_age_days=body.max_age_days,
                      region=body.region or None,
                      severity=body.severity, notify=body.notify,
                      note=(body.note or "").strip()[:1024] or None)
        session.add(r)
        session.flush()
        out = _rule_dict(r, set())
        _audit(session, request, user, "alert_rule.create", f"rule:{key}",
               {k: v for k, v in out.items() if k not in ("id", "custom")})
        session.commit()
        return out

    @app.delete("/api/alert-rules/{rule_id}")
    def alert_rule_delete(rule_id: int, request: Request, user: User = Depends(admin_user),
                          session: Session = Depends(db)):
        from ...db.models import Alert, AlertRule
        from ...seeds.loader import _toml

        r = session.get(AlertRule, rule_id)
        if r is None:
            raise HTTPException(404, "rule not found")
        if r.key in {x["key"] for x in _toml("alert_rules.toml")["rule"]}:
            raise HTTPException(400, "a default rule cannot be deleted: switch it off instead")
        n = session.scalar(select(func.count()).select_from(Alert).where(Alert.rule_id == r.id))
        _audit(session, request, user, "alert_rule.delete", f"rule:{r.key}",
               {"name": r.name, "alerts_removed": n})
        session.delete(r)
        session.commit()
        return {"deleted": r.name, "alerts_removed": n}

    @app.patch("/api/alert-rules/{rule_id}")
    def alert_rule_patch(rule_id: int, body: RulePatch, request: Request,
                         user: User = Depends(admin_user), session: Session = Depends(db)):
        from ...db.models import AlertRule

        r = session.get(AlertRule, rule_id)
        if r is None:
            raise HTTPException(404, "rule not found")
        patch = body.model_dump(exclude_unset=True)
        if "severity" in patch and patch["severity"] not in ("warn", "alert"):
            raise HTTPException(400, "severity is warn|alert")
        for k in ("enabled", "notify", "severity", "name"):
            if k in patch and patch[k] is None:
                raise HTTPException(400, f"{k} cannot be empty")
        if "name" in patch:
            patch["name"] = _rule_name(patch["name"])
        if patch.get("threshold") is not None and r.kind not in ("pregnant", "protocol_band") \
                and patch["threshold"] <= 0:
            raise HTTPException(400, "the threshold must be greater than zero")
        for k in ("window_days", "max_age_days"):
            if patch.get(k) is not None and not 1 <= patch[k] <= 3650:
                raise HTTPException(400, f"{k} is 1 to 3650 days")
        if "window_days" in patch and patch["window_days"] is not None \
                and r.kind not in WINDOW_KINDS:
            raise HTTPException(400, f"a {r.kind} rule has no window")
        if "window_days" in patch and patch["window_days"] is None \
                and r.kind in WINDOW_KINDS:
            raise HTTPException(400, "a window of at least 1 day is required")
        changes = {k: {"from": getattr(r, k), "to": v} for k, v in patch.items()
                   if getattr(r, k) != v}
        for k, v in patch.items():
            setattr(r, k, v)
        _audit(session, request, user, "alert_rule.update", f"rule:{r.key}", changes)
        session.commit()
        return {"id": r.id, "changes": changes}

    return {
        "_notify_stored": _notify_stored,
        "_rule_name": _rule_name,
        "alert_rule_create": alert_rule_create,
        "alert_rule_delete": alert_rule_delete,
        "alert_rule_metrics": alert_rule_metrics,
        "alert_rule_patch": alert_rule_patch,
        "notify_get": notify_get,
        "notify_put": notify_put,
        "notify_test": notify_test,
    }
