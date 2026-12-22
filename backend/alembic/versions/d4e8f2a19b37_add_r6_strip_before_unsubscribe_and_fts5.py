"""add_r6_strip_before_unsubscribe_and_fts5

Revision ID: d4e8f2a19b37
Revises: 6c7c31c080ae
Create Date: 2026-12-22 15:40:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.exc import OperationalError

# revision identifiers, used by Alembic.
revision: str = "d4e8f2a19b37"
down_revision: Union[str, Sequence[str], None] = "6c7c31c080ae"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema with strip_before_text, unsubscribe_url, and SQLite FTS5 index."""
    with op.batch_alter_table("newsletters", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("strip_before_text", sa.String(length=200), nullable=True)
        )
        batch_op.add_column(
            sa.Column("unsubscribe_url", sa.String(length=2048), nullable=True)
        )

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        try:
            op.execute(
                sa.text(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
                        subject,
                        body,
                        content='entries',
                        content_rowid='rowid',
                        tokenize='unicode61 remove_diacritics 2'
                    )
                    """
                )
            )
        except OperationalError as exc:
            if "no such module: fts5" in str(exc).lower():
                return
            raise

        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
                    INSERT INTO entries_fts(rowid, subject, body)
                    VALUES (new.rowid, new.subject, new.body);
                END
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
                    INSERT INTO entries_fts(entries_fts, rowid, subject, body)
                    VALUES ('delete', old.rowid, old.subject, old.body);
                END
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE OF subject, body ON entries BEGIN
                    INSERT INTO entries_fts(entries_fts, rowid, subject, body)
                    VALUES ('delete', old.rowid, old.subject, old.body);
                    INSERT INTO entries_fts(rowid, subject, body)
                    VALUES (new.rowid, new.subject, new.body);
                END
                """
            )
        )
        op.execute(sa.text("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')"))


def downgrade() -> None:
    """Downgrade schema by removing SQLite FTS5 index and newsletter columns."""
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS entries_au"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS entries_ad"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS entries_ai"))
        op.execute(sa.text("DROP TABLE IF EXISTS entries_fts"))

    with op.batch_alter_table("newsletters", schema=None) as batch_op:
        batch_op.drop_column("unsubscribe_url")
        batch_op.drop_column("strip_before_text")
