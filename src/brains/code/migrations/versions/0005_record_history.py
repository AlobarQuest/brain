"""record history: keep the old version of every record

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-25

"""

from collections.abc import Sequence

from alembic import op

from src.core.history_ddl import create_history_tables, drop_history_tables, track, untrack

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = {
    "rule": "rules",
    "lesson": "lessons",
    "exemplar": "exemplars",
    "road": "roads",
}


def upgrade() -> None:
    create_history_tables(op)
    for record_type, table in TABLES.items():
        track(op, record_type, table)


def downgrade() -> None:
    for table in TABLES.values():
        untrack(op, table)
    drop_history_tables(op)
