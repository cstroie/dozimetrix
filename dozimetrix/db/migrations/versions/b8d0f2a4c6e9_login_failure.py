"""login_failure: the sign-in throttle's counts survive a restart

Revision ID: b8d0f2a4c6e9
Revises: a7c9e1b3d5f8
Create Date: 2026-12-13 12:00:00
"""
import sqlalchemy as sa
from alembic import op

from dozimetrix.db.types import AsciiId

revision = 'b8d0f2a4c6e9'
down_revision = 'a7c9e1b3d5f8'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'login_failure',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('key', AsciiId(32), nullable=False),
        sa.Column('at', sa.Double(), nullable=False),  # FLOAT is 4 bytes on MariaDB
    )
    op.create_index('ix_login_failure_key_at', 'login_failure', ['key', 'at'])


def downgrade() -> None:
    op.drop_index('ix_login_failure_key_at', table_name='login_failure')
    op.drop_table('login_failure')
