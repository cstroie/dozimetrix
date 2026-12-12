"""his_server: drop the request window (the gateway's $match decides now)

Revision ID: a7c9e1b3d5f8
Revises: f6c8e0a2b4d7
Create Date: 2026-12-12 15:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = 'a7c9e1b3d5f8'
down_revision = 'f6c8e0a2b4d7'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('his_server') as b:
        b.drop_column('window_before_h')
        b.drop_column('window_after_h')


def downgrade() -> None:
    with op.batch_alter_table('his_server') as b:
        b.add_column(sa.Column('window_before_h', sa.Integer(), nullable=True, server_default='168'))
        b.add_column(sa.Column('window_after_h', sa.Integer(), nullable=True, server_default='2'))
