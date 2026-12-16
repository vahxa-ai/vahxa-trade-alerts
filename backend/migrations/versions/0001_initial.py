"""Initial schema (specs/schema.sql as of 2026-12-15).

Revision ID: 0001
Revises:
Create Date: 2026-12-15

The SQL lives next to this file so it can be read and reviewed as SQL. From now on, schema changes
go in new migrations and are mirrored in specs/schema.sql, which documents the target schema.
"""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).with_suffix(".sql")


def upgrade() -> None:
    # exec_driver_sql: run verbatim, without SQLAlchemy parsing ":name" bind parameters.
    op.get_bind().exec_driver_sql(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("The initial migration is irreversible; drop the database instead.")
