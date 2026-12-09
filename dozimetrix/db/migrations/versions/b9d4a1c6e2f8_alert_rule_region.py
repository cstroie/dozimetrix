"""alert_rule.region: a rule limited to one body region (CT exam code), e.g. head values

Revision ID: b9d4a1c6e2f8
Revises: a7c3e9f1d5b2
Create Date: 2026-12-09 12:00:00
"""
from alembic import op
import sqlalchemy as sa

revision = 'b9d4a1c6e2f8'
down_revision = 'a7c3e9f1d5b2'
branch_labels = None
depends_on = None

# the shipped CTDIvol rules whose rationale is a head notification value (AAPM); a rule the
# user renamed keeps its name, one whose name is still the default gets the "head" one
_HEAD_RULES = {
    "ct-ctdivol-80": ("CT: CTDIvol ≥ 80 mGy", "CT head: CTDIvol ≥ 80 mGy"),
    "ct-ctdivol-paed-50": ("CT: CTDIvol ≥ 50 mGy in a child under 6",
                           "CT head: CTDIvol ≥ 50 mGy in a child under 6"),
    "ct-ctdivol-paed-60": ("CT: CTDIvol ≥ 60 mGy in a child (under 18)",
                           "CT head: CTDIvol ≥ 60 mGy in a child (under 18)"),
}


def upgrade() -> None:
    op.add_column('alert_rule', sa.Column('region', sa.String(16), nullable=True))
    rule = sa.table('alert_rule', sa.column('key', sa.String), sa.column('name', sa.String),
                    sa.column('region', sa.String))
    for key, (old, new) in _HEAD_RULES.items():
        op.execute(rule.update().where(rule.c.key == key).values(region='head'))
        op.execute(rule.update().where((rule.c.key == key) & (rule.c.name == old))
                   .values(name=new))


def downgrade() -> None:
    op.drop_column('alert_rule', 'region')
