"""study.ct_dose_checked_at: when QR last looked for the study's CT dose report

Revision ID: c9a4e1b7d2f6
Revises: b7d3e9f1a2c4
Create Date: 2026-12-04 10:00:00
"""
from alembic import op
import sqlalchemy as sa

revision = 'c9a4e1b7d2f6'
down_revision = 'b7d3e9f1a2c4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('study', sa.Column('ct_dose_checked_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('study', 'ct_dose_checked_at')
