"""add_passkeys_and_webauthn_user_id

Revision ID: e7f1a4b28c90
Revises: d4e8f2a19b37
Create Date: 2027-01-01 15:24:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7f1a4b28c90"
down_revision: Union[str, Sequence[str], None] = "d4e8f2a19b37"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "passkeys",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "aaguid",
            sa.String(),
            nullable=False,
            server_default="00000000-0000-0000-0000-000000000000",
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("transports", sa.Text(), nullable=True),
        sa.Column(
            "device_type",
            sa.String(),
            nullable=False,
            server_default="singleDevice",
        ),
        sa.Column(
            "backed_up",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("settings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("webauthn_user_id", sa.String(), nullable=True)
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("settings", schema=None) as batch_op:
        batch_op.drop_column("webauthn_user_id")
    op.drop_table("passkeys")
