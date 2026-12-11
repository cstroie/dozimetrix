"""Readers' visual grading of DX/CR images (imagequality/grading.py): the blind queue, the
image as displayed (each opening audited) and the grades."""

from __future__ import annotations

from pathlib import Path

from fastapi import Body, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from ...db.models import User
from ..app import _audit  # imported when create_app() runs

READERS = {"reader", "admin"}
VIEWERS = {"reader", "pid", "admin"}  # may open the full image (burned-in identifiers)


def register(app, h) -> dict:
    """Add this area's routes to ``app``; ``h`` holds create_app's shared helpers."""
    current_user = h.current_user
    db = h.db
    settings = h.settings

    def reader_user(user: User = Depends(current_user)) -> User:
        if not user.role_set() & READERS:
            raise HTTPException(403, "the reader role is required")
        return user

    def _cache():
        from ...imagequality.cache import ImageCache

        return ImageCache(Path(settings.data_dir) / "imagecache")

    @app.get("/api/grading/scale")
    def grading_scale(user: User = Depends(reader_user)):
        from ...imagequality import grading

        return {"grades": grading.GRADES, "defects": grading.DEFECTS}

    @app.get("/api/grading/next")
    def grading_next(device: int | None = None, skip: str | None = None,
                     user: User = Depends(reader_user), session: Session = Depends(db)):
        """The next image of the blind queue, with nothing that gives away the automatic
        result; ``skip``: comma-separated ids already on the reader's screen or skipped."""
        from ...imagequality import grading

        skipped = {int(x) for x in (skip or "").split(",") if x.strip().isdigit()}
        cands = grading.candidates(session, user.id, _cache(), device, skipped)
        iid = grading.pick(cands)
        return {"item": grading.blind_item(session, iid) if iid is not None else None,
                "left": len(cands), "done": grading.progress(session, user.id),
                "grades": grading.GRADES, "defects": grading.DEFECTS}

    @app.get("/api/grading/images/{iq_id}/pixels")
    def grading_pixels(iq_id: int, request: Request, user: User = Depends(current_user),
                       session: Session = Depends(db)):
        """The image as displayed, 16-bit little endian, row by row (X-Rows, X-Columns,
        X-Spacing): for the reader's viewer. Each opening is audited; the image is then held
        in the cache for later grading."""
        from ...db.models import ImageQuality as IQ
        from ...db.models import Study

        if not user.role_set() & VIEWERS:
            raise HTTPException(403, "the image is shown to readers (and the pid role)")
        r = session.get(IQ, iq_id)
        st = session.get(Study, r.study_id) if r is not None else None
        if r is None or st is None:
            raise HTTPException(404, "image not found")
        cache = _cache()
        path = cache.path(st.study_uid, r.sop_instance_uid)
        if not path.is_file():
            raise HTTPException(404, "no longer in the image cache")
        try:
            from ...imagequality import grading

            body, rows, cols, spacing = grading.pixels(path)
        except ImportError:
            raise HTTPException(501, "numpy is not installed (pip install dozimetrix[iq])") from None
        except Exception as e:  # noqa: BLE001 – a damaged or unreadable file
            raise HTTPException(422, f"the image cannot be shown: {type(e).__name__}") from None
        cache.hold(st.study_uid, r.sop_instance_uid)
        _audit(session, request, user, "iq.image", f"iq:{iq_id}", {"study_id": st.id})
        session.commit()
        headers = {"X-Rows": str(rows), "X-Columns": str(cols),
                   "Cache-Control": "no-store, private"}
        if spacing:
            headers["X-Spacing"] = f"{spacing:g}"
        return Response(body, media_type="application/octet-stream", headers=headers)

    @app.put("/api/grading/images/{iq_id}/grade")
    def grading_grade(iq_id: int, request: Request, body: dict = Body(...),
                      user: User = Depends(reader_user), session: Session = Depends(db)):
        """A reader's grade: {grade 0-5, defects: [...], source: queue|study, seconds}."""
        from ...imagequality import grading

        try:
            row, g = grading.save(session, iq_id, user.id, body.get("grade"),
                                  body.get("defects"), body.get("source") or "study",
                                  body.get("seconds"))
        except grading.GradeError as e:
            raise HTTPException(400, str(e)) from e
        except LookupError:
            raise HTTPException(404, "image not found") from None
        _audit(session, request, user, "iq.grade", f"iq:{iq_id}",
               {"grade": g.grade, "source": g.criteria["source"],
                "defects": g.criteria["defects"]})
        session.commit()
        return {"saved": True, "done": grading.progress(session, user.id)}

    return {}
