"""The device registry as the rest of the code sees it: merged aliases resolve to their
physical device, which also gives them its display name. Every module that groups or labels
by device goes through here, so a room reads the same in charts, lists, reports and alerts."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db.models import Device


def physical_id(device: Device) -> int:
    """The physical (merge target) id of one device."""
    return device.merged_into_id or device.id


def label(device: Device) -> str:
    """The name a device is shown under: its display name, else its station name."""
    return device.display_name or device.station_name or f"Device {device.id}"


def physical_ids(session: Session) -> dict[int, int]:
    """device id -> physical (merge target) id."""
    return {i: (m or i) for i, m in session.execute(select(Device.id, Device.merged_into_id))}


def device_names(session: Session) -> dict[int, str]:
    """device id -> display name of its physical device (aliases show the merged name)."""
    devs = {i: (m, name, station) for i, m, name, station in session.execute(
        select(Device.id, Device.merged_into_id, Device.display_name, Device.station_name))}
    out = {}
    for i, (merged, _name, _station) in devs.items():
        pid, (_, pname, pstation) = (merged, devs[merged]) if merged in devs else (i, devs[i])
        out[i] = pname or pstation or f"Device {pid}"  # label() of the physical device
    return out


def device_name(session: Session, device: Device) -> str:
    """The name ``device_names`` gives one device (its physical device's label), without loading
    them all."""
    if device.merged_into_id is not None:
        physical = session.get(Device, device.merged_into_id)
        if physical is not None:
            return label(physical)
    return label(device)


def overrides(session: Session) -> dict[int, str]:
    """device id -> modality override (few or none; applied at query time)."""
    return dict(session.execute(select(Device.id, Device.modality_override)
                                .where(Device.modality_override.is_not(None))).all())


# ------------------------------------------------------------------ the same scanner, twice

# Serial numbers good enough to say two device records are one scanner: at least this long and
# with a digit (registries hold "*", "1", "42", "SERIALNO", "DeviceSerialNumber" too)
MIN_SERIAL = 5


def strong_serial(serial: str | None) -> str:
    """The serial number, case-folded, when it can identify a scanner; else ""."""
    from .ingest.identity import real_serial

    s = real_serial(serial).casefold()
    if len(s) < MIN_SERIAL or not any(ch.isdigit() for ch in s) or s == "deviceserialnumber":
        return ""
    return s


def same_scanner(a: Device, b: Device) -> bool:
    """Two records of one scanner: the same strong serial number, and the same model when both
    name one."""
    sa = strong_serial(a.serial_number)
    if not sa or sa != strong_serial(b.serial_number):
        return False
    ma, mb = (a.model_name or "").strip().casefold(), (b.model_name or "").strip().casefold()
    return not (ma and mb and ma != mb)


def adopt(alias: Device, survivor: Device) -> None:
    """Make `alias` a record of `survivor` (a physical device): it counts under it and takes its
    settings, as a merge on the Devices page does."""
    alias.merged_into_id = survivor.id
    for f in ("is_local", "modality_override", "his_policy", "decommissioned",
              "decommissioned_on", "image_quality"):
        setattr(alias, f, getattr(survivor, f))


def _audit(session: Session, survivor: Device, merged: list[int], reason: str, **detail) -> None:
    from .db.models import AuditLog

    session.add(AuditLog(username="system", action="device.merge",
                         target=f"device:{survivor.id}",
                         detail={"survivor_id": survivor.id, "merged": merged, "reason": reason,
                                 **detail}))


def alias_of_study(session: Session, new: Device, study_device: Device, study_uid: str) -> bool:
    """A device record created by an object of a study that already has its device: the same
    scanner described differently (e.g. one object with the Device Observer UID, one without).
    Merged into it when the serial numbers prove it; else left for the Devices page."""
    survivor = session.get(Device, physical_id(study_device)) or study_device
    if new.id == survivor.id or not (same_scanner(new, study_device)
                                     or same_scanner(new, survivor)):
        return False
    adopt(new, survivor)
    _audit(session, survivor, [new.id], "another object of the same study, same serial number",
           study_uid=study_uid)
    return True


def merge_empty_duplicates(session: Session) -> dict:
    """Device records with no study, not merged, whose strong serial number (and model) matches
    exactly one physical device that has studies: merged into it. Ambiguous ones are left for the
    Devices page."""
    from sqlalchemy import exists

    from .db.models import Study

    has_study = exists().where(Study.device_id == Device.id)
    empty = list(session.scalars(select(Device).where(
        Device.merged_into_id.is_(None), ~has_study)))
    by_serial: dict[str, list[Device]] = {}
    for d in session.scalars(select(Device).where(Device.serial_number.is_not(None))):
        if s := strong_serial(d.serial_number):
            by_serial.setdefault(s, []).append(d)
    studies = {i for (i,) in session.execute(select(Study.device_id).where(
        Study.device_id.is_not(None)).distinct())}
    phys = physical_ids(session)
    merged, ambiguous = [], []
    for d in empty:
        s = strong_serial(d.serial_number)
        if not s:
            continue
        # the physical devices of the matching records that hold studies (theirs or an alias's)
        targets = {phys[o.id] for o in by_serial.get(s, ())
                   if o.id != d.id and same_scanner(d, o) and o.id in studies}
        targets.discard(d.id)
        if len(targets) != 1:
            if targets:
                ambiguous.append(d.id)
            continue
        survivor = session.get(Device, targets.pop())
        adopt(d, survivor)
        _audit(session, survivor, [d.id], "no study, same serial number and model")
        merged.append(d.id)
    session.flush()
    return {"merged": len(merged), "ambiguous": len(ambiguous), "merged_ids": merged,
            "ambiguous_ids": ambiguous}


# ------------------------------------------------------------------- provisional studies

PROVISIONAL_HOURS = 3.0  # as long as query/retrieve waits for a study to settle (Settle)


def awaiting_dose_report(session: Session, study_ids, now: dt.datetime,
                         hours: float = PROVISIONAL_HOURS) -> set[int]:
    """The CT studies among ``study_ids`` whose dose is still provisional: known only from
    image headers although their scanner sends dose reports (it has sent one before), and
    first received less than ``hours`` ago. Their dose report is likely still on its way and
    will replace the header estimate, so their alerts are held back (notify.dispatch) and the
    study page says so."""
    from .db.models import IngestedObject, Study

    ids = list(set(study_ids))
    if not ids:
        return set()
    rows = session.execute(select(Study.id, Study.device_id, Study.created_at).where(
        Study.id.in_(ids), Study.modality == "CT", Study.source_kind == "ct_header",
        Study.device_id.is_not(None))).all()
    if not rows:
        return set()
    devices = {r.device_id for r in rows}
    sending = set(session.scalars(select(Study.device_id).where(
        Study.device_id.in_(devices), Study.source_kind == "ct_rdsr").distinct()))
    rows = [r for r in rows if r.device_id in sending]
    if not rows:
        return set()
    first = dict(session.execute(
        select(IngestedObject.study_id, func.min(IngestedObject.received_at))
        .where(IngestedObject.study_id.in_([r.id for r in rows]))
        .group_by(IngestedObject.study_id)).all())
    horizon = now - dt.timedelta(hours=hours)
    return {r.id for r in rows
            if (first.get(r.id) or r.created_at or now) > horizon}
