"""Diagnostic image quality of DX/CR exposures, from the processed images (see docs/image-quality.md).

The images come from the PACS (already received during the normal sync for devices without a
dose report, or fetched on request), are kept one day in ``data_dir/imagecache``, and are scored
by a separate process (``dozimetrix iq``), never in the serialised ingest path. Pixel work needs
the optional extra ``dozimetrix[imagequality]`` (numpy); without it the reason is stored.
"""

from __future__ import annotations

DX_PRESENTATION = {"1.2.840.10008.5.1.4.1.1.1": "CR",  # CR
                   "1.2.840.10008.5.1.4.1.1.1.1": "DX"}  # DX for presentation
# 2: edges away from the outline and the markers; chest lung noise, field below the lungs.
# 3: no sharpness under heavy edge enhancement; display clipping well inside the anatomy; cut-off.
ALGO_VERSION = 3
# by Dozimetrix's own exam codes: a chest exam is measured with ``chest=True``
CHEST_CODES = {("nom-rx", "XR-CHEST"), ("nom-rx", "XR-CHESTBED")}
# exams of a limb's end, which enters the field from one side only: anatomy reaching two sides
# or more is cut off (a knee, an elbow, a wrist or a long bone crosses two sides by design)
LIMB_END_CODES = {("nom-rx", c) for c in ("XR-HAND", "XR-FING", "XR-THUMB", "XR-FOOT",
                                          "XR-FOREFT", "XR-TOE")}


def eligible(sop_class_uid: str, info: dict) -> bool:
    """An image to score: CR or DX for presentation, original (not derived, not a secondary
    capture). ``info`` holds ``image_type`` / ``presentation_intent`` (from the header)."""
    if str(sop_class_uid) not in DX_PRESENTATION or info.get("for_processing"):
        return False
    itype = [str(x).upper() for x in info.get("image_type") or []]
    if itype and itype[0] != "ORIGINAL":
        return False
    return str(info.get("presentation_intent") or "FOR PRESENTATION").upper() != "FOR PROCESSING"
