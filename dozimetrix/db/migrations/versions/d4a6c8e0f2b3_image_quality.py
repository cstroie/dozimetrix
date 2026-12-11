"""image quality: device.image_quality, iq_request, image_quality, image_grade

Revision ID: d4a6c8e0f2b3
Revises: c3f5a7d9e1b4
Create Date: 2026-12-11 16:00:00
"""
from alembic import op
import sqlalchemy as sa

from dozimetrix.db.types import AsciiId, JSONType, Text

revision = 'd4a6c8e0f2b3'
down_revision = 'c3f5a7d9e1b4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('device', sa.Column('image_quality', sa.Boolean(), nullable=False,
                                      server_default='0'))
    op.create_table(
        'iq_request',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('study_id', sa.Integer(), sa.ForeignKey('study.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('source', AsciiId(8), nullable=False),
        sa.Column('status', AsciiId(8), nullable=False),
        sa.Column('reason', Text(255), nullable=True),
        sa.Column('requested_by', Text(64), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('claimed_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_iq_request_study_id', 'iq_request', ['study_id'])
    op.create_index('ix_iq_request_status', 'iq_request', ['status'])
    op.create_table(
        'image_quality',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('study_id', sa.Integer(), sa.ForeignKey('study.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('event.id', ondelete='SET NULL'),
                  nullable=True),
        sa.Column('sop_instance_uid', AsciiId(64), nullable=False, unique=True),
        sa.Column('series_uid', AsciiId(64), nullable=True),
        sa.Column('status', AsciiId(8), nullable=False),
        sa.Column('reason', Text(255), nullable=True),
        sa.Column('algo_version', sa.SmallInteger(), nullable=False),
        sa.Column('computed_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column('acquired_at', sa.DateTime(), nullable=True),
        sa.Column('level', sa.SmallInteger(), nullable=True),
        sa.Column('baseline_key', AsciiId(128), nullable=True),
        sa.Column('baseline_n', sa.Integer(), nullable=True),
        sa.Column('di', sa.Float(), nullable=True),
        sa.Column('di_source', AsciiId(16), nullable=True),
        sa.Column('noise', sa.Float(), nullable=True),
        sa.Column('clip_frac', sa.Float(), nullable=True),
        sa.Column('edge_mm', sa.Float(), nullable=True),
        sa.Column('cnr', sa.Float(), nullable=True),
        sa.Column('halo', sa.Float(), nullable=True),
        sa.Column('unused_frac', sa.Float(), nullable=True),
        sa.Column('subscores', JSONType, nullable=True),
        sa.Column('suggestions', JSONType, nullable=True),
        sa.Column('metrics', JSONType, nullable=True),
    )
    op.create_index('ix_image_quality_study_id', 'image_quality', ['study_id'])
    op.create_index('ix_image_quality_event_id', 'image_quality', ['event_id'])
    op.create_index('ix_image_quality_baseline_key', 'image_quality', ['baseline_key'])
    op.create_table(
        'image_grade',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sop_instance_uid', AsciiId(64), nullable=False),
        sa.Column('study_id', sa.Integer(), sa.ForeignKey('study.id', ondelete='SET NULL'),
                  nullable=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('app_user.id', ondelete='SET NULL'),
                  nullable=True),
        sa.Column('grade', sa.SmallInteger(), nullable=False),
        sa.Column('criteria', JSONType, nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_image_grade_sop_instance_uid', 'image_grade', ['sop_instance_uid'])


def downgrade() -> None:
    op.drop_index('ix_image_grade_sop_instance_uid', table_name='image_grade')
    op.drop_table('image_grade')
    op.drop_index('ix_image_quality_baseline_key', table_name='image_quality')
    op.drop_index('ix_image_quality_event_id', table_name='image_quality')
    op.drop_index('ix_image_quality_study_id', table_name='image_quality')
    op.drop_table('image_quality')
    op.drop_index('ix_iq_request_status', table_name='iq_request')
    op.drop_index('ix_iq_request_study_id', table_name='iq_request')
    op.drop_table('iq_request')
    op.drop_column('device', 'image_quality')
