"""device.decommissioned and device.decommissioned_on

Revision ID: b7d3e9f1a2c4
Revises: e2b4d6f8a0c1
Create Date: 2026-12-02 18:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = 'b7d3e9f1a2c4'
down_revision = 'e2b4d6f8a0c1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('device', schema=None) as batch_op:
        batch_op.add_column(sa.Column('decommissioned', sa.Boolean(), server_default='0',
                                      nullable=False))
        batch_op.add_column(sa.Column('decommissioned_on', sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('device', schema=None) as batch_op:
        batch_op.drop_column('decommissioned_on')
        batch_op.drop_column('decommissioned')
