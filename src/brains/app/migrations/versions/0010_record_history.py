"""record history: keep the old version of every record

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-25

"""

from collections.abc import Sequence

from alembic import op

from src.core.history_ddl import create_history_tables, drop_history_tables, track, untrack

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = {
    "app_knowledge": "app_knowledge",
    "repository": "repositories",
}
APP_BOOKKEEPING = (
    "updated_at",
    "onboarding_status",
    "last_onboarded_at",
    "last_onboarding_error",
)


def upgrade() -> None:
    create_history_tables(op)
    # A newer chunk's supersedes_id would block deleting the chunk it replaced.
    op.drop_constraint("app_knowledge_supersedes_id_fkey", "app_knowledge", type_="foreignkey")
    # Left active by code that predates AppKnowledge._status_sets_is_active. The unique index
    # covers active rows, so each one blocks capturing the same text again.
    op.execute(
        "UPDATE app_knowledge SET is_active = false "
        "WHERE is_active AND status IN ('deprecated', 'superseded')"
    )
    for record_type, table in TABLES.items():
        track(op, record_type, table)
    track(op, "app", "apps", ignore=APP_BOOKKEEPING)


def downgrade() -> None:
    untrack(op, "apps")
    # NOT VALID: a chunk that another one names may have been deleted since.
    op.execute(
        "ALTER TABLE app_knowledge ADD CONSTRAINT app_knowledge_supersedes_id_fkey "
        "FOREIGN KEY (supersedes_id) REFERENCES app_knowledge (id) NOT VALID"
    )
    for table in TABLES.values():
        untrack(op, table)
    drop_history_tables(op)
