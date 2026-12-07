"""Nomenclature v2.0: English codes, list names without "ro-"; the migration keeps every link."""

import csv
from pathlib import Path

import pytest
from sqlalchemy import select

from dozimetrix import nomenclature, pack, refcache
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import (
    AppSetting,
    ClassificationStatus,
    Code,
    CodeMapping,
    CodeSystem,
    Study,
    StudyIndication,
    SurveyRow,
    SurveyUpload,
)
from dozimetrix.db.session import make_engine, make_sessionmaker
from dozimetrix.seeds.loader import load_all

BEFORE = "c9a4e1b7d2f6"  # the revision before the rename
NEW = ("nom-ct", "nom-ct-contrast", "nom-rx", "nom-rx-projection", "nom-indications")


def _csv(path):
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def test_rename_table_matches_the_lists():
    rows = nomenclature.renames()
    for key in NEW:
        codes = [r["code"] for r in _csv(pack.CORE_SEEDS / "codes" / f"{key}.csv")]
        assert len(codes) == len(set(codes)), key
        assert sorted(codes) == sorted(r["new_code"] for r in rows if r["new_system"] == key), key
        ro = [r["code"] for r in _csv(pack.PACKS / "ro" / "seeds" / "names" / f"{key}.csv")]
        assert ro == codes, key  # every code has its Romanian name, in the same order
    old = {(r["old_system"], r["old_code"]) for r in rows}
    assert len(old) == len(rows)
    olds = {r["old_code"] for r in rows if r["old_code"] != r["new_code"]}
    assert not olds & {r["new_code"] for r in rows}  # one pass renames without chains
    frozen = (Path(__file__).resolve().parent.parent / "dozimetrix" / "db" / "migrations"
              / "versions" / "d2e8f4a6b1c3_nomenclature_v2.csv")
    assert _csv(frozen) == rows  # the migration's copy is the seed table


@pytest.mark.parametrize(("typed", "means"), [
    ("CT-CR", "CT-HEAD"), ("rg-th", "XR-CHEST"), ("TRM-TCE", "TRA-TBI"), ("ONC-BPL-DGN", "ONC-LNG-DGN"),
    ("RG-*", "XR-*"), ("TRM-*", "TRA-*"), ("CT-*", "CT-*"), ("CT-HEAD", "CT-HEAD"), ("T1", "T1")])
def test_alias(typed, means):
    assert nomenclature.alias(typed) == means


@pytest.fixture
def old_db(tmp_path):
    url = f"sqlite:///{tmp_path / 'v1.sqlite3'}"
    upgrade(url, BEFORE)
    maker = make_sessionmaker(make_engine(url))
    with maker() as s:  # the state a v1 install is in: old keys, old codes, human decisions
        ct = CodeSystem(key="ro-nom-ct", name="Nomenclator CT")
        ind = CodeSystem(key="ro-nom-indications", name="Indicații")
        s.add_all([ct, ind])
        s.flush()
        head = Code(system_id=ct.id, code="CT-CR", meaning="CT craniocerebral")
        chest = Code(system_id=ct.id, code="CT-TH", meaning="CT torace")
        tbi = Code(system_id=ind.id, code="TRM-TCE", meaning="Traumatism cranioencefalic")
        s.add_all([head, chest, tbi])
        s.flush()
        s.add(CodeMapping(code_id=head.id, match_field="study_description", match_value="craniu",
                          modality="CT", status=ClassificationStatus.confirmed))
        # a core insert: the ORM would write columns that later migrations add
        st_id = s.execute(Study.__table__.insert().values(
            study_uid="1.2.3", modality="CT", source_kind="test")).inserted_primary_key[0]
        s.add(StudyIndication(study_id=st_id, code_id=tbi.id, status="confirmed"))
        up = SurveyUpload(institution="SP1", period="2026-01", sha256="0" * 64, status="active")
        s.add(up)
        s.flush()
        s.add(SurveyRow(upload_id=up.id, institution="SP1", period="2026-01", exam_code="CT-CR",
                        indication="TRM-TCE", ndrl_exam="CT-CAP"))
        s.add(AppSetting(key="review.audit.ct", value={"items": [{"code": "CT-CR"}]}))
        s.add(AppSetting(key="setup.done", value=True))
        s.commit()
        ids = {"head": head.id, "chest": chest.id, "tbi": tbi.id, "ct": ct.id}
    return url, maker, ids


def test_migration_renames_in_place(old_db, monkeypatch):
    url, maker, ids = old_db
    upgrade(url)
    with maker() as s:
        assert s.get(CodeSystem, ids["ct"]).key == "nom-ct"
        assert (s.get(Code, ids["head"]).code, s.get(Code, ids["chest"]).code) == ("CT-HEAD", "CT-CHEST")
        assert s.get(Code, ids["tbi"]).code == "TRA-TBI"
        assert s.scalar(select(CodeMapping.code_id)) == ids["head"]  # the human mapping follows
        assert s.scalar(select(StudyIndication.code_id)) == ids["tbi"]
        assert s.get(AppSetting, "review.audit.ct") is None  # caches with codes: rebuilt
        row = s.scalar(select(SurveyRow))  # the central survey's text codes follow; OMS 838 stays
        assert (row.exam_code, row.indication, row.ndrl_exam) == ("CT-HEAD", "TRA-TBI", "CT-CAP")
        assert s.get(AppSetting, "setup.done") is not None
        assert s.get(AppSetting, "pack") is None  # no Romanian DRL codes: nothing to record
        # then `dozimetrix seed`: a Romanian install keeps the Romanian names, no duplicate lists
        monkeypatch.setattr(pack, "fallback", None)
        refcache.clear()
        assert pack.active(s).key == "ro"
        load_all(s)
        s.commit()
        assert s.get(Code, ids["head"]).meaning == "CT craniocerebral"
        assert s.get(Code, ids["tbi"]).meaning == "Traumatism cranioencefalic"
        keys = list(s.scalars(select(CodeSystem.key)))
        assert not [k for k in keys if k.startswith("ro-nom")] and keys.count("nom-ct") == 1
        assert s.scalar(select(CodeMapping.code_id)) == ids["head"]
        n = len(s.scalars(select(Code.id).where(Code.system_id == ids["ct"])).all())
        assert n == len(_csv(pack.CORE_SEEDS / "codes" / "nom-ct.csv"))  # nothing left over
    refcache.clear()


def test_migration_records_the_romanian_pack(old_db):
    url, maker, _ = old_db
    with maker() as s:
        s.delete(s.get(AppSetting, "setup.done"))  # older than the wizard, like staging
        s.add(CodeSystem(key="ro-drl-ms838-2025", name="NRD OMS 838/2025"))
        s.commit()
    upgrade(url)
    with maker() as s:
        assert s.get(AppSetting, "pack").value == "ro"


def test_migration_goes_back(old_db):
    from alembic import command

    from dozimetrix.db.migrate import alembic_config

    url, maker, ids = old_db
    upgrade(url)
    command.downgrade(alembic_config(url), BEFORE)
    with maker() as s:
        assert s.get(CodeSystem, ids["ct"]).key == "ro-nom-ct"
        assert s.get(Code, ids["head"]).code == "CT-CR" and s.get(Code, ids["tbi"]).code == "TRM-TCE"
        row = s.scalar(select(SurveyRow))
        assert (row.exam_code, row.indication) == ("CT-CR", "TRM-TCE")


def test_fresh_database_migrates_without_lists(tmp_path):
    upgrade(f"sqlite:///{tmp_path / 'fresh.sqlite3'}")  # nothing to rename: no error


def test_generic_names_are_english(session, monkeypatch):
    monkeypatch.setattr(pack, "fallback", "generic")
    refcache.clear()
    load_all(session)
    sys_ = session.scalar(select(CodeSystem).where(CodeSystem.key == "nom-ct"))
    head = session.scalar(select(Code).where(Code.system_id == sys_.id, Code.code == "CT-HEAD"))
    assert (head.meaning, head.chapter) == ("CT head", "HEAD")
    assert sys_.name.startswith("Dozimetrix nomenclature")
    refcache.clear()
