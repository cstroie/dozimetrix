"""revoked_session: signing out ends this device's session only

Revision ID: c9e1a3b5d7f0
Revises: b8d0f2a4c6e9
Create Date: 2026-12-13 13:00:00
"""
import sqlalchemy as sa
from alembic import op

from dozimetrix.db.types import AsciiId

revision = 'c9e1a3b5d7f0'
down_revision = 'b8d0f2a4c6e9'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'revoked_session',
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('app_user.id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('nonce', AsciiId(32), primary_key=True),
        sa.Column('exp', sa.Double(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('revoked_session')
