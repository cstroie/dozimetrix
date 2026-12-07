"""Dozimetrix nomenclatures v2.0: English codes, list names without "ro-"

The CT, radiography and indication lists are the application's own classification, not a
Romanian regulation: their codes become English (CT-CR -> CT-HEAD, RG-TH -> XR-CHEST,
TRM-TCE -> TRA-TBI) and their keys lose the country prefix (ro-nom-ct -> nom-ct). The rows are
renamed in place, so every mapping, classification, indication and reference value that
points at them (by id) follows. The names are written by the next ``dozimetrix seed``: English,
or the country pack's own (the Romanian pack keeps the Romanian ones).

An install from before country packs that holds the Romanian DRL codes gets its pack written
down (``pack`` = ``ro``); downgrading leaves it.

The pairs are frozen in d2e8f4a6b1c3_nomenclature_v2.csv (a copy of
seeds/nomenclator_renames.csv as it was). The central survey rows' exam and indication codes (text) are
renamed too. The mapping-audit caches, which hold codes, are dropped; the nightly maintenance rebuilds them.

Revision ID: d2e8f4a6b1c3
Revises: c9a4e1b7d2f6
Create Date: 2026-12-07 12:00:00
"""
import csv
from pathlib import Path

from alembic import op
import sqlalchemy as sa

revision = 'd2e8f4a6b1c3'
down_revision = 'c9a4e1b7d2f6'
branch_labels = None
depends_on = None

PAIRS = Path(__file__).with_suffix(".csv")


def _pairs() -> list[dict]:
    with PAIRS.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


code_system = sa.table("code_system", sa.column("id", sa.Integer), sa.column("key", sa.String))
code = sa.table("code", sa.column("id", sa.Integer), sa.column("system_id", sa.Integer),
                sa.column("code", sa.String))
app_setting = sa.table("app_setting", sa.column("key", sa.String))


def _rename(forward: bool) -> None:
    conn = op.get_bind()
    a, b = ("old", "new") if forward else ("new", "old")
    rows = _pairs()
    for src, dst in {r[f"{a}_system"]: r[f"{b}_system"] for r in rows}.items():
        ids = {k: conn.execute(sa.select(code_system.c.id).where(code_system.c.key == k)).scalar()
               for k in (src, dst)}
        if ids[src] is None:  # a fresh database (nothing seeded yet), or already renamed
            continue
        if ids[dst] is not None:
            raise RuntimeError(f"code systems {src} and {dst} both exist (seeded before "
                               "migrating?): restore the backup, migrate, then seed")
        sid = ids[src]
        for r in rows:
            if r[f"{a}_system"] == src and r["old_code"] != r["new_code"]:
                conn.execute(code.update()
                             .where(code.c.system_id == sid, code.c.code == r[f"{a}_code"])
                             .values(code=r[f"{b}_code"]))
        conn.execute(code_system.update().where(code_system.c.id == sid).values(key=dst))
    # the central survey keeps the nomenclature codes as text (exam_code: CT and radiography,
    # indication); the DRL codes (edrl_exam, ndrl_exam) are other lists
    for col, lists in (("exam_code", ("ro-nom-ct", "ro-nom-rx")), ("indication", ("ro-nom-indications",))):
        column = sa.column(col, sa.String)
        survey = sa.table("survey_row", column)
        for r in rows:
            if r["old_system"] in lists and r["old_code"] != r["new_code"]:
                conn.execute(survey.update().where(column == r[f"{a}_code"])
                             .values({col: r[f"{b}_code"]}))
    conn.execute(app_setting.delete().where(app_setting.c.key.like("review.audit.%")))


def _record_pack() -> None:
    """An install from before country packs that holds the Romanian DRL codes is Romanian:
    write the choice down (``app_setting`` ``pack``) instead of leaving it to be inferred."""
    conn = op.get_bind()
    setting = sa.table("app_setting", sa.column("key", sa.String), sa.column("value", sa.JSON))
    if conn.execute(sa.select(setting.c.key).where(setting.c.key == "pack")).first():
        return
    if conn.execute(sa.select(code_system.c.id)
                    .where(code_system.c.key == "ro-drl-ms838-2025")).first():
        conn.execute(setting.insert().values(key="pack", value="ro"))


def upgrade() -> None:
    _rename(True)
    _record_pack()


def downgrade() -> None:
    _rename(False)
