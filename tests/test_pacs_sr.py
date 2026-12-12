"""Sending a study's dose SR and summary SR to the PACS (C-STORE to a fake PACS)."""

import socket

import pytest
from pydicom.dataset import Dataset
from pynetdicom import AE, evt
from pynetdicom.sop_class import StudyRootQueryRetrieveInformationModelFind as FIND
from sqlalchemy import select

from dozimetrix.api import data
from dozimetrix.db.models import PacsSrSend, QRStudySeen, Study
from dozimetrix.export import rdsr, summary_sr
from dozimetrix.ingest.parse import parse
from dozimetrix.ingest.store import Store
from dozimetrix.net import pacs_sr, qr
from dozimetrix.seeds.loader import load_all
from tests import dicom_factory as f

SECRET = b"p" * 32


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StorePACS:
    """Answers C-FIND for its studies and series and keeps what is C-STOREd to it."""

    def __init__(self, objects, status=0x0000):
        self.objects, self.stored, self.status = list(objects), [], status
        self.ae = AE(ae_title="FAKEPACS")
        self.ae.add_supported_context(FIND)
        for uid in (rdsr.RDSR_SOP, summary_sr.BASIC_TEXT_SR):
            self.ae.add_supported_context(uid)
        self.port = _free_port()
        self.server = self.ae.start_server(
            ("127.0.0.1", self.port), block=False,
            evt_handlers=[(evt.EVT_C_FIND, self.on_find), (evt.EVT_C_STORE, self.on_store)])

    def on_find(self, event):
        q = event.identifier
        objs = [o for o in self.objects + self.stored
                if o.StudyInstanceUID == q.StudyInstanceUID]
        if q.QueryRetrieveLevel == "STUDY" and objs:
            o, r = objs[0], Dataset()
            r.QueryRetrieveLevel = "STUDY"
            for k in ("StudyInstanceUID", "PatientID", "PatientName", "AccessionNumber",
                      "StudyDate", "StudyTime"):
                setattr(r, k, o.get(k, ""))
            yield 0xFF00, r
        elif q.QueryRetrieveLevel == "SERIES":
            seen = set()
            for o in objs:
                if o.SeriesInstanceUID in seen:
                    continue
                seen.add(o.SeriesInstanceUID)
                r = Dataset()
                r.QueryRetrieveLevel = "SERIES"
                r.StudyInstanceUID, r.SeriesInstanceUID = o.StudyInstanceUID, o.SeriesInstanceUID
                r.Modality = o.Modality
                r.SeriesNumber = o.get("SeriesNumber", "")
                r.SeriesDescription = o.get("SeriesDescription", "")
                yield 0xFF00, r

    def on_store(self, event):
        if self.status in (0x0000, 0xB007):
            ds = event.dataset
            ds.file_meta = event.file_meta
            self.stored.append(ds)
        return self.status

    def stop(self):
        self.server.shutdown()


@pytest.fixture
def pacs_of():
    made = []

    def make(objects, **kw):
        p = StorePACS(objects, **kw)
        made.append(p)
        return p, qr.Node("127.0.0.1", p.port, "FAKEPACS", "DOZIMETRIX", timeout=10)
    yield make
    for p in made:
        p.stop()


def _study(session, ds):
    load_all(session)
    r = Store(session, SECRET).store(parse(ds))
    return session.get(Study, r.study_id)


def _send(session, st, node, tmp_path):
    return pacs_sr.send(session, st, SECRET, node, "PACS",
                        data.study_page(session, st.id, tmp_path), "tester")


def test_header_study_gets_both_srs_with_the_pacs_attributes(session, pacs_of, tmp_path):
    img = f.dx_image(study_uid="8.1", sop_uid="8.1.1")
    st = _study(session, img)
    st.accession = "1803321"  # ours, given by the HIS: the PACS has none
    img.AccessionNumber, img.PatientName = "", "PACS^NAME"
    pacs, node = pacs_of([img])
    session.add(QRStudySeen(study_uid="8.1", first_seen_at=st.study_datetime, instances=1,
                            changed_at=st.study_datetime, retrieved_instances=1))
    out = _send(session, st, node, tmp_path)
    assert [x["status"] for x in out.sent] == ["stored", "stored"]
    dose, summ = pacs.stored
    assert dose.SOPClassUID == rdsr.RDSR_SOP and summ.SOPClassUID == summary_sr.BASIC_TEXT_SR
    assert dose.SeriesInstanceUID == summ.SeriesInstanceUID and dose.SeriesNumber == 9900
    assert dose.AccessionNumber == "" and str(summ.PatientName) == "PACS^NAME"
    assert session.get(QRStudySeen, "8.1").retrieved_instances == 3  # not "grown"
    rows = session.scalars(select(PacsSrSend).where(PacsSrSend.study_id == st.id)).all()
    assert {r.kind for r in rows} == {"dose", "summary"} and rows[0].sent_by == "tester"

    # unchanged: nothing sent again; the series is ours, so not "taken"
    again = _send(session, st, node, tmp_path)
    assert again.sent == [] and set(again.unchanged) == {"dose", "summary"}
    # changed (the weight arrived): a new summary under a new SOP Instance UID
    st.weight_kg = 20.0
    third = _send(session, st, node, tmp_path)
    kinds = {x["kind"] for x in third.sent}
    assert "summary" in kinds and len({o.SOPInstanceUID for o in pacs.stored}) == len(pacs.stored)


def test_device_dose_report_is_refused(session, pacs_of, tmp_path):
    sr = f.proj_rdsr(study_uid="8.2", sop_uid="8.2.1")
    st = _study(session, sr)
    _pacs, node = pacs_of([sr])
    with pytest.raises(pacs_sr.SendRefused, match="own dose report"):
        _send(session, st, node, tmp_path)


def test_a_device_sr_in_the_pacs_stops_a_header_study(session, pacs_of, tmp_path):
    img = f.dx_image(study_uid="8.3", sop_uid="8.3.1")
    st = _study(session, img)
    other = f.proj_rdsr(study_uid="8.3", sop_uid="8.3.9")  # arrived at the PACS, not to us
    pacs, node = pacs_of([img, other])
    with pytest.raises(pacs_sr.SendRefused, match="dose report"):
        _send(session, st, node, tmp_path)
    assert pacs.stored == []


def test_study_not_in_the_pacs_and_a_refusal_are_reported(session, pacs_of, tmp_path):
    st = _study(session, f.dx_image(study_uid="8.4", sop_uid="8.4.1"))
    _pacs, node = pacs_of([])
    with pytest.raises(pacs_sr.SendRefused, match="does not hold"):
        _send(session, st, node, tmp_path)
    img = f.dx_image(study_uid="8.4", sop_uid="8.4.1")
    _pacs, node = pacs_of([img], status=0xA700)  # out of resources
    out = _send(session, st, node, tmp_path)
    assert {x["status"] for x in out.sent} == {"failed"}
    assert _send(session, st, node, tmp_path).sent  # a failure is tried again
