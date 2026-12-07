"""study.effective_dose_msv: the CT effective dose estimate (DLP x k), stored for window rules

Revision ID: a7c3e9f1d5b2
Revises: d2e8f4a6b1c3
Create Date: 2026-12-07 12:00:00
"""
from alembic import op
import sqlalchemy as sa

revision = 'a7c3e9f1d5b2'
down_revision = 'd2e8f4a6b1c3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('study', sa.Column('effective_dose_msv', sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column('study', 'effective_dose_msv')
