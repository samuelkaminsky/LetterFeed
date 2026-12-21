"""add_entry_url_and_newsletter_imap_flags

Revision ID: b8d4f02c5e13
Revises: a7c3e91b4d02
Create Date: 2026-12-20 18:12:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b8d4f02c5e13"
down_revision: Union[str, Sequence[str], None] = "a7c3e91b4d02"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("entries", schema=None) as batch_op:
        batch_op.add_column(sa.Column("url", sa.String(length=2048), nullable=True))
    with op.batch_alter_table("newsletters", schema=None) as batch_op:
        batch_op.add_column(sa.Column("mark_as_read", sa.Boolean(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "keep_in_folder",
                sa.Boolean(),
                nullable=True,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("newsletters", schema=None) as batch_op:
        batch_op.drop_column("keep_in_folder")
        batch_op.drop_column("mark_as_read")
    with op.batch_alter_table("entries", schema=None) as batch_op:
        batch_op.drop_column("url")
