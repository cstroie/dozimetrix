"""event.wed_topo_mm / wed_topo_method: Dw estimated from the topogram

Revision ID: c4e6a8b0d2f3
Revises: a7c9e1b3d5f2
Create Date: 2026-12-17 20:00:00
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = 'c4e6a8b0d2f3'
down_revision = 'a7c9e1b3d5f2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('event', schema=None) as batch_op:
        batch_op.add_column(sa.Column('wed_topo_mm', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('wed_topo_method', sa.String(length=24).with_variant(mysql.VARCHAR(charset='ascii', collation='ascii_bin', length=24), 'mariadb').with_variant(mysql.VARCHAR(charset='ascii', collation='ascii_bin', length=24), 'mysql'), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('event', schema=None) as batch_op:
        batch_op.drop_column('wed_topo_method')
        batch_op.drop_column('wed_topo_mm')
