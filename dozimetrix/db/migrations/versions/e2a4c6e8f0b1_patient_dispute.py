"""patient dispute: data a patient contests is kept out of the DRL statistics

Revision ID: e2a4c6e8f0b1
Revises: d1f3b5c7e9a2
Create Date: 2026-12-17 14:00:00
"""
import sqlalchemy as sa
from alembic import op

from dozimetrix.db.types import Text

revision = 'e2a4c6e8f0b1'
down_revision = 'd1f3b5c7e9a2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('patient', sa.Column('dispute_note', Text(255), nullable=True))
    op.add_column('patient', sa.Column('dispute_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('patient', 'dispute_at')
    op.drop_column('patient', 'dispute_note')
