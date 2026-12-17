"""study phantom: an admin marks one study as test / phantom (or not), over the patient flag

Revision ID: a7c9e1b3d5f2
Revises: e2a4c6e8f0b1
Create Date: 2026-12-17 16:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = 'a7c9e1b3d5f2'
down_revision = 'e2a4c6e8f0b1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('study', sa.Column('is_test', sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('study') as batch:
        batch.drop_column('is_test')
