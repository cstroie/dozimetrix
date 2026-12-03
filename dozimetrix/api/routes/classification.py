"""Classification review: exam texts mapped to codes, the unclassified and the code lists."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ... import review
from ...db.models import User
from ..app import DecisionIn, _audit  # imported when create_app() runs


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    admin_user = h.admin_user
    current_user = h.current_user
    db = h.db

    # ------------------------------------------------------------------ classification

    def _review(fn):
        try:
            return fn()
        except review.ReviewError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/classification/summary")
    def classification_summary(user: User = Depends(current_user),
                               session: Session = Depends(db)):
        return review.cached_summary(session)

    @app.get("/api/classification/unclassified")
    def classification_unclassified(family: str = "rx", limit: int = 100,
                                    user: User = Depends(current_user),
                                    session: Session = Depends(db)):
        return _review(lambda: review.cached_unclassified(session, family, min(max(limit, 1), review.STORE_LIMIT)))

    @app.get("/api/classification/audit")
    def classification_audit(family: str = "rx", user: User = Depends(current_user),
                             session: Session = Depends(db)):
        """Every local text that got an exam code (Mapping audit); stored, recounted nightly."""
        out = _review(lambda: review.cached_audit(session, family))
        session.commit()  # a recount is stored
        return out

    @app.get("/api/classification/mappings")
    def classification_mappings(user: User = Depends(current_user),
                                session: Session = Depends(db)):
        return review.mappings(session)

    @app.put("/api/classification/mappings")
    def classification_decide(body: DecisionIn, request: Request,
                              user: User = Depends(admin_user),
                              session: Session = Depends(db)):
        out = _review(lambda: review.decide(session, body.family, body.field, body.text,
                                            body.code))
        _audit(session, request, user, "classification.decide",
               f"{body.family}:{body.field}", out)
        session.commit()
        return out

    @app.get("/api/codes/{system}")
    def code_list(system: str, user: User = Depends(current_user),
                  session: Session = Depends(db)):
        return _review(lambda: review.codes(session, system))

    return {
        "_review": _review,
        "classification_audit": classification_audit,
        "classification_decide": classification_decide,
        "classification_mappings": classification_mappings,
        "classification_summary": classification_summary,
        "classification_unclassified": classification_unclassified,
        "code_list": code_list,
    }
