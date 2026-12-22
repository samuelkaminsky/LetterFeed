"""add_r5_entry_derived_fields_and_metadata_updated_at

Revision ID: 6c7c31c080ae
Revises: c9e5a13d7f24
Create Date: 2026-12-22 06:38:41.269077

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6c7c31c080ae"
down_revision: Union[str, Sequence[str], None] = "c9e5a13d7f24"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("entries", schema=None) as batch_op:
        batch_op.add_column(sa.Column("summary", sa.String(length=512), nullable=True))
        batch_op.add_column(
            sa.Column("lead_image_url", sa.String(length=2048), nullable=True)
        )
    with op.batch_alter_table("settings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("metadata_updated_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("settings", schema=None) as batch_op:
        batch_op.drop_column("metadata_updated_at")
    with op.batch_alter_table("entries", schema=None) as batch_op:
        batch_op.drop_column("lead_image_url")
        batch_op.drop_column("summary")
