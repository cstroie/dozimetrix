"""user_pref.key holds a workspace name as written (utf8mb4, binary collation)

Revision ID: e5b7d9f1a3c6
Revises: d4a6c8e0f2b3
Create Date: 2026-12-12 12:00:00
"""
from alembic import op

from dozimetrix.db.types import AsciiId, NameKey

revision = 'e5b7d9f1a3c6'
down_revision = 'd4a6c8e0f2b3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # an ASCII column refused "workspace.My audit · CT" (illegal mix of collations); SQLite has no
    # character sets, so only MariaDB changes
    if op.get_bind().dialect.name in ("mysql", "mariadb"):
        op.alter_column('user_pref', 'key', existing_type=AsciiId(128), type_=NameKey(128),
                        existing_nullable=False)


def downgrade() -> None:
    if op.get_bind().dialect.name in ("mysql", "mariadb"):
        op.execute("DELETE FROM user_pref WHERE `key` <> CONVERT(`key` USING ascii)")
        op.alter_column('user_pref', 'key', existing_type=NameKey(128), type_=AsciiId(128),
                        existing_nullable=False)
