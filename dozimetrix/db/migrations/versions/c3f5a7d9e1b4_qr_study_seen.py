"""qr_study_seen: what query/retrieve saw of a study in the PACS (object count, when)

Revision ID: c3f5a7d9e1b4
Revises: b9d4a1c6e2f8
Create Date: 2026-12-09 15:00:00
"""
from alembic import op
import sqlalchemy as sa

from dozimetrix.db.types import AsciiId

revision = 'c3f5a7d9e1b4'
down_revision = 'b9d4a1c6e2f8'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'qr_study_seen',
        sa.Column('study_uid', AsciiId(64), primary_key=True),
        sa.Column('first_seen_at', sa.DateTime(), nullable=False),
        sa.Column('instances', sa.Integer(), nullable=True),
        sa.Column('changed_at', sa.DateTime(), nullable=False),
        sa.Column('retrieved_instances', sa.Integer(), nullable=True),
        sa.Column('retrieved_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_qr_study_seen_first_seen_at', 'qr_study_seen', ['first_seen_at'])


def downgrade() -> None:
    op.drop_index('ix_qr_study_seen_first_seen_at', table_name='qr_study_seen')
    op.drop_table('qr_study_seen')
