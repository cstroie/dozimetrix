"""One scanner, two device records: merged by itself only when the serial numbers prove it."""

import pytest
from sqlalchemy import select

from dozimetrix import devices
from dozimetrix.db.models import AuditLog, Device, Study
from dozimetrix.ingest.parse import parse
from dozimetrix.ingest.store import Store
from tests import dicom_factory as f

SECRET = b"d" * 32


@pytest.mark.parametrize(("serial", "ok"), [
    ("106194", True), ("1KA19Z2016", True), ("HRM-019", True), (" 32649 ", True),
    ("42", False), ("1251", False), ("*", False), ("SERIALNO", False), ("serial", False),
    ("DeviceSerialNumber", False), ("00000", False), ("CTABC", False), (None, False)])
def test_strong_serial(serial, ok):
    assert bool(devices.strong_serial(serial)) is ok


def _dev(**kw):
    return Device(identity_key=kw.pop("key"), **kw)


def test_same_scanner():
    a = _dev(key="a", serial_number="106194", model_name="SOMATOM go.Now", manufacturer="SIEMENS")
    b = _dev(key="b", serial_number="106194 ", model_name="somatom go.now",
             manufacturer="Siemens Healthineers")  # the vendor renamed itself: still one scanner
    c = _dev(key="c", serial_number="106194", model_name="SOMATOM go.Up")
    d = _dev(key="d", serial_number="106194")  # no model: the serial decides
    assert devices.same_scanner(a, b) and devices.same_scanner(a, d)
    assert not devices.same_scanner(a, c)
    assert not devices.same_scanner(_dev(key="e", serial_number="CT", station_name="CT"),
                                    _dev(key="f", serial_number="CT", station_name="CT"))


def _objects(serial):
    """A CT study whose image headers come first (no Device Observer UID), then its dose report
    (with one): two identities of one scanner."""
    img = f.ct_series_image(study_uid="7.7.7", sop_uid="7.7.7.1")
    rdsr = f.ct_rdsr(study_uid="7.7.7", sop_uid="7.7.7.2", observer_uid="1.2.826.0.1.106194")
    for ds in (img, rdsr):
        ds.DeviceSerialNumber = serial
    return img, rdsr


def _store(session, objs):
    st = Store(session, SECRET)
    for ds in objs:
        assert st.store(parse(ds)).status == "imported"
    session.flush()
    return st


def test_second_identity_of_a_study_becomes_an_alias(session):
    st = _store(session, _objects("SN106194"))
    study = session.scalar(select(Study).where(Study.study_uid == "7.7.7"))
    recs = list(session.scalars(select(Device).where(Device.serial_number == "SN106194")))
    assert len(recs) == 2
    alias = next(d for d in recs if d.id != study.device_id)
    assert alias.merged_into_id == study.device_id and st.stats["devices_aliased"] == 1
    log = session.scalar(select(AuditLog).where(AuditLog.action == "device.merge"))
    assert log.detail["merged"] == [alias.id] and log.detail["study_uid"] == "7.7.7"


def test_weak_serial_is_left_for_the_admin(session):
    _store(session, _objects("CT"))
    recs = list(session.scalars(select(Device).where(Device.serial_number == "CT")))
    assert len(recs) == 2 and all(d.merged_into_id is None for d in recs)


def test_merge_empty_duplicates(session):
    def add(key, serial, model, studies=0, merged_into=None, **kw):
        d = Device(identity_key=key, serial_number=serial, model_name=model,
                   merged_into_id=merged_into, **kw)
        session.add(d)
        session.flush()
        for i in range(studies):
            session.add(Study(study_uid=f"{key}.{i}", modality="CT", device_id=d.id,
                              source_kind="test"))
        return d

    real = add("k1", "117606", "SOMATOM go.All", studies=3, is_local=True)
    empty = add("k2", "117606", "SOMATOM go.All")  # the case: 0 studies, same serial
    other_model = add("k3", "117606", "SOMATOM go.Up")  # same serial, other model: not it
    weak = add("k4", "CT", "Incisive CT")
    add("k5", "CT", "Incisive CT", studies=2)
    # two physical devices share the serial: ambiguous, left alone
    a1 = add("k6", "106194", "SOMATOM go.Now", studies=1)
    a2 = add("k7", "106194", "SOMATOM go.Now", studies=1)
    amb = add("k8", "106194", "SOMATOM go.Now")
    # an alias holds the studies: the empty record goes to the alias's physical device
    phys = add("k9", "552042", "Incisive CT")
    add("k10", "552042", "Incisive CT", studies=2, merged_into=phys.id)
    via_alias = add("k11", "552042", "Incisive CT")

    out = devices.merge_empty_duplicates(session)
    assert empty.merged_into_id == real.id and empty.is_local  # takes the survivor's settings
    assert via_alias.merged_into_id == phys.id
    assert other_model.merged_into_id is None and weak.merged_into_id is None
    assert amb.merged_into_id is None and a1.merged_into_id is None and a2.merged_into_id is None
    assert (out["merged"], out["ambiguous"]) == (2, 1)
    assert devices.merge_empty_duplicates(session)["merged"] == 0  # nothing left to do
