"""patient export: one patient's data for a subject access request, audit-logged."""

import datetime as dt
import json
import os

from sqlalchemy import select

from dozimetrix import cli, subject_access
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import AuditLog, Event, ImageQuality, Patient, Study
from dozimetrix.db.session import make_engine, make_sessionmaker


def _db(tmp_path):
    url = f"sqlite:///{tmp_path / 'sa.sqlite3'}"
    upgrade(url)
    maker = make_sessionmaker(make_engine(url))
    with maker() as s:
        for i, pid in enumerate(["1850101123456", "2900202654321"]):
            p = Patient(patient_id=pid, name=f"DOE^{i}", birth_date=dt.date(1985, 1, 1),
                        pseudo_id=f"P-AAAAA-0000{i}", legacy_sha256="x" * 64)
            s.add(p)
            s.flush()
            st = Study(study_uid=f"5.5.{i}", patient_id=p.id, modality="CT",
                       study_datetime=dt.datetime(2026, 11, 1 + i, 9), source_kind="test",
                       total_dlp=100.0 + i)
            st.events.append(Event(event_uid=f"ev{i}", dlp=100.0 + i))
            s.add(st)
            s.flush()
            s.add(ImageQuality(study_id=st.id, sop_instance_uid=f"5.5.{i}.1", status="done",
                               algo_version=1, level=4, subscores={"noise": 90}))
        s.commit()
    return url, maker


def test_export_holds_the_patient_and_only_their_studies(tmp_path):
    _url, maker = _db(tmp_path)
    with maker() as s:
        (p,) = subject_access.find(s, "p-aaaaa-00000")  # the pseudonym, any case
        assert subject_access.find(s, "1850101123456")[0].id == p.id  # or the ID as received
        out = subject_access.export(s, p)
    assert out["patient"]["name"] == "DOE^0" and "legacy_sha256" not in out["patient"]
    assert [st["study_uid"] for st in out["studies"]] == ["5.5.0"]
    assert out["studies"][0]["events"][0]["dlp"] == 100.0
    assert [q["sop_instance_uid"] for q in out["studies"][0]["image_quality"]] == ["5.5.0.1"]
    assert out["studies"][0]["image_grades"] == []
    json.dumps(out)  # plain JSON throughout


def test_cli_writes_a_private_file_and_an_audit_row(tmp_path, capsys):
    url, maker = _db(tmp_path)
    f = tmp_path / "out.json"
    assert cli.main(["patient", "export", "2900202654321", "-o", str(f), "--url", url,
                     "--by", "dpo"]) == 0
    assert oct(os.stat(f).st_mode & 0o777) == "0o600"
    assert json.loads(f.read_text())["patient"]["pseudo_id"] == "P-AAAAA-00001"
    with maker() as s:
        a = s.scalar(select(AuditLog).where(AuditLog.action == "identify"))
        assert (a.username, a.target) == ("dpo", "patient:P-AAAAA-00001")
    assert cli.main(["patient", "export", "nobody", "--url", url]) == 2
