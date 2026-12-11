"""Phase-0 probe: fetch one DX/CR image of a device into memory and describe it.

What the scorer has to handle depends on what the PACS actually sends: the transfer syntax
(compressed or not: which decoders), the photometric interpretation and VOI LUT, the pixel
spacing, the shutter, and which exposure indicator the vendor writes (standard EI/DI or a private
one). Patient identifiers and every PN value are left out of the output.
"""

from __future__ import annotations

import resource
import time

from sqlalchemy import select

REDACT = {"PatientName", "PatientID", "PatientBirthDate", "OtherPatientIDs",
          "OtherPatientIDsSequence", "OtherPatientNames", "PatientAddress",
          "PatientTelephoneNumbers", "PatientMotherBirthName", "AccessionNumber",
          "IssuerOfPatientID", "PatientBirthName"}
SHOWN = ("SOPClassUID", "Modality", "Manufacturer", "ManufacturerModelName", "SoftwareVersions",
         "ImageType", "PresentationIntentType", "BodyPartExamined", "ViewPosition",
         "ProtocolName", "SeriesDescription", "AcquisitionDeviceProcessingDescription",
         "Rows", "Columns", "BitsAllocated", "BitsStored", "HighBit", "PixelRepresentation",
         "PhotometricInterpretation", "PresentationLUTShape", "RescaleIntercept", "RescaleSlope",
         "RescaleType", "WindowCenter", "WindowWidth", "VOILUTFunction", "PixelSpacing",
         "ImagerPixelSpacing", "PixelSpacingCalibrationType", "EstimatedRadiographicMagnificationFactor",
         "DistanceSourceToDetector", "DistanceSourceToPatient", "ShutterShape",
         "ShutterLeftVerticalEdge", "ShutterRightVerticalEdge", "ShutterUpperHorizontalEdge",
         "ShutterLowerHorizontalEdge", "CenterOfCircularShutter", "RadiusOfCircularShutter",
         "KVP", "ExposureTime", "XRayTubeCurrent", "Exposure", "ExposureInuAs",
         "RelativeXRayExposure", "ExposureIndex", "TargetExposureIndex", "DeviationIndex",
         "SensitivityValue", "Sensitivity", "Grid", "FilterType", "FilterMaterial",
         "ExposureControlMode", "ExposureControlModeDescription", "ImageAndFluoroscopyAreaDoseProduct",
         "EntranceDoseInmGy", "DetectorType", "DetectorID", "DetectorTemperature",
         "FieldOfViewShape", "FieldOfViewDimensions", "LossyImageCompression",
         "LossyImageCompressionRatio", "PatientSize", "PatientWeight", "PatientAge", "PatientSex")


def _value(elem) -> str:
    if elem.VR == "SQ":
        return f"<sequence of {len(elem.value)} item(s)>"
    if elem.VR == "PN":
        return "<redacted PN>"
    if elem.VR in ("OB", "OW", "OF", "OD", "OL", "UN") or elem.tag == 0x7FE00010:
        return f"<{elem.VR}, {len(elem.value or b'')} bytes>"
    s = str(elem.value)
    return s if len(s) <= 96 else s[:93] + "..."


def describe(ds) -> list[str]:
    """Lines describing one dataset (no patient identifiers)."""
    meta = getattr(ds, "file_meta", None)
    ts = str(getattr(meta, "TransferSyntaxUID", "") or "")
    out = [f"TransferSyntaxUID: {ts} ({_ts_name(ts)})"]
    for kw in SHOWN:
        if kw in ds:
            out.append(f"{kw}: {_value(ds[kw])}")
    for seq in ("VOILUTSequence", "ModalityLUTSequence", "PresentationLUTSequence"):
        if seq in ds:
            items = ds[seq].value
            item = items[0]
            desc = item.get("LUTDescriptor")
            out.append(f"{seq}: {len(items)} item(s), descriptor {list(desc) if desc else '?'}, "
                       f"explanation {item.get('LUTExplanation', '')!r}")
    out.append("-- private elements --")
    for elem in _walk(ds):
        if elem.tag.is_private and elem.keyword not in REDACT:
            creator = getattr(elem, "private_creator", None) or ""
            out.append(f"{elem.tag} [{creator}] {elem.VR} {elem.name!s:.40}: {_value(elem)}")
    return out


def _walk(ds, depth: int = 0):
    for elem in ds:
        if elem.keyword in REDACT:
            continue
        yield elem
        if elem.VR == "SQ" and depth < 2 and elem.tag.is_private:
            for item in elem.value:
                yield from _walk(item, depth + 1)


def _ts_name(uid: str) -> str:
    try:
        from pydicom.uid import UID

        return UID(uid).name
    except Exception:  # noqa: BLE001 - informative only
        return "?"


def pixels(ds) -> list[str]:
    """Decode the pixels: time, peak memory, value range (or why it failed)."""
    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.monotonic()
    try:
        arr = ds.pixel_array
    except Exception as e:  # noqa: BLE001 - any decoder failure is the finding
        return [f"pixel_array FAILED: {type(e).__name__}: {e}"]
    dt_s = time.monotonic() - t0
    rss1 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return [f"pixel_array: shape {arr.shape} dtype {arr.dtype} min {arr.min()} max {arr.max()} "
            f"in {dt_s:.2f} s; peak RSS {rss0 / 1024:.0f} -> {rss1 / 1024:.0f} MB"]


def pick_study(session, device_id: int, study_uid: str | None):
    """(study_uid, sop_instance_uid) of the newest header-sourced study of the device (or the
    one given), with one of its exposures' SOP Instance UIDs."""
    from ..db.models import Device, Event, Study

    if study_uid:
        st = session.scalar(select(Study).filter_by(study_uid=study_uid))
    else:
        ids = [device_id, *session.scalars(select(Device.id).filter_by(merged_into_id=device_id))]
        st = session.scalar(select(Study).where(Study.device_id.in_(ids),
                                                Study.source_kind == "header")
                            .order_by(Study.study_datetime.desc()).limit(1))
    if st is None:
        return None, None
    sop = session.scalar(select(Event.event_uid).filter_by(study_id=st.id).order_by(Event.id))
    return st.study_uid, sop


def fetch_one(node, study_uid: str, sop: str | None):
    """The image ``sop`` (else the first DX/CR image) of the study, fetched into memory."""
    from ..net import qr

    for se in qr.find_series(node, study_uid):
        if se["modality"] not in ("DX", "CR"):
            continue
        sops = qr.series_images(node, study_uid, se["uid"])
        if not sops:
            continue
        want = sop if sop in sops else (None if sop else sops[0])
        if want is None:
            continue
        got = qr.fetch_images(node, study_uid, se["uid"], [want])
        if got:
            return se, got[0]
    return None, None
