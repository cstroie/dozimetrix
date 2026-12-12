"""pacs_sr_send: dose and summary SRs sent to the PACS

Revision ID: f6c8e0a2b4d7
Revises: e5b7d9f1a3c6
Create Date: 2026-12-12 13:00:00
"""
import sqlalchemy as sa
from alembic import op

from dozimetrix.db.types import AsciiId, Text

revision = 'f6c8e0a2b4d7'
down_revision = 'e5b7d9f1a3c6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'pacs_sr_send',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('study_id', sa.Integer(), sa.ForeignKey('study.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('kind', AsciiId(16), nullable=False),
        sa.Column('sop_instance_uid', AsciiId(64), nullable=False),
        sa.Column('content_hash', AsciiId(64), nullable=False),
        sa.Column('node', Text(64), nullable=True),
        sa.Column('status', AsciiId(16), nullable=False),
        sa.Column('message', Text(255), nullable=True),
        sa.Column('sent_by', Text(64), nullable=True),
        sa.Column('sent_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_pacs_sr_send_study_id', 'pacs_sr_send', ['study_id'])


def downgrade() -> None:
    op.drop_index('ix_pacs_sr_send_study_id', table_name='pacs_sr_send')
    op.drop_table('pacs_sr_send')
