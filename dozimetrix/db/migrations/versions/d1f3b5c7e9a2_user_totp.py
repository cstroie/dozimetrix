"""user totp: a second factor at sign-in

Revision ID: d1f3b5c7e9a2
Revises: c9e1a3b5d7f0
Create Date: 2026-12-17 12:00:00
"""
import sqlalchemy as sa
from alembic import op

from dozimetrix.db.types import AsciiId, JSONType

revision = 'd1f3b5c7e9a2'
down_revision = 'c9e1a3b5d7f0'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('app_user', sa.Column('totp_secret', AsciiId(255), nullable=True))
    op.add_column('app_user', sa.Column('totp_last_step', sa.Integer(), nullable=True))
    op.add_column('app_user', sa.Column('recovery_hashes', JSONType(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('app_user') as batch:
        batch.drop_column('recovery_hashes')
        batch.drop_column('totp_last_step')
        batch.drop_column('totp_secret')
