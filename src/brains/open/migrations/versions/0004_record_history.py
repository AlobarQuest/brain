"""record history: keep the old version of every record

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-25

"""

from collections.abc import Sequence

from alembic import op

from src.core.history_ddl import create_history_tables, drop_history_tables, track, untrack

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = {
    "thought": "thoughts",
}


def upgrade() -> None:
    create_history_tables(op)
    for record_type, table in TABLES.items():
        track(op, record_type, table)


def downgrade() -> None:
    for table in TABLES.values():
        untrack(op, table)
    drop_history_tables(op)
