"""The device registry as the rest of the code sees it: merged aliases resolve to their
physical device, which also gives them its display name. Every module that groups or labels
by device goes through here, so a room reads the same in charts, lists, reports and alerts."""

from __future__ import annotations

from sqlalchemy import select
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
