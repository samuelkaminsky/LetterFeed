"""add_v4_newsletter_cleanup_icon_and_imap_idle

Revision ID: c9e5a13d7f24
Revises: b8d4f02c5e13
Create Date: 2026-12-21 05:36:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9e5a13d7f24"
down_revision: Union[str, Sequence[str], None] = "b8d4f02c5e13"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("newsletters", schema=None) as batch_op:
        batch_op.add_column(sa.Column("icon_url", sa.String(length=500), nullable=True))
        batch_op.add_column(
            sa.Column("strip_after_text", sa.String(length=200), nullable=True)
        )
        batch_op.add_column(
            sa.Column("subject_strip_prefix", sa.String(length=120), nullable=True)
        )
    with op.batch_alter_table("settings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "imap_idle_enabled",
                sa.Boolean(),
                nullable=True,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("settings", schema=None) as batch_op:
        batch_op.drop_column("imap_idle_enabled")
    with op.batch_alter_table("newsletters", schema=None) as batch_op:
        batch_op.drop_column("subject_strip_prefix")
        batch_op.drop_column("strip_after_text")
        batch_op.drop_column("icon_url")
