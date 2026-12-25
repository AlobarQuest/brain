"""Tables and triggers behind record history, for each brain's migrations.

Migrations that have run depend on these functions, so don't change what one creates. Add a
function, and call it from a new migration.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# The arguments are the record type, then the columns whose change alone saves no version.
_KEEP_VERSION = """
CREATE FUNCTION keep_version() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    ignored text[] := TG_ARGV[1:];
BEGIN
    IF TG_OP = 'UPDATE' AND to_jsonb(OLD) - ignored = to_jsonb(NEW) - ignored THEN
        RETURN NULL;
    END IF;
    INSERT INTO record_history (record_type, record_id, op, tx, actor, snapshot)
    VALUES (TG_ARGV[0], OLD.id::text, TG_OP, txid_current(),
            nullif(current_setting('brain.actor', true), ''), to_jsonb(OLD));
    RETURN NULL;
END $$
"""


def _now_column(name: str) -> sa.Column:
    return sa.Column(
        name, sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )


def create_history_tables(op: Any) -> None:
    op.create_table(
        "record_history",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("record_type", sa.Text(), nullable=False),
        sa.Column("record_id", sa.Text(), nullable=False),
        sa.Column("op", sa.Text(), nullable=False),
        sa.Column("tx", sa.BigInteger(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=True),
        _now_column("at"),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
    )
    op.create_index("ix_record_history_record", "record_history", ["record_type", "record_id"])
    op.create_index("ix_record_history_tx", "record_history", ["tx"])
    op.create_index("ix_record_history_at", "record_history", ["at"])
    op.create_table(
        "pending_changes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("record_type", sa.Text(), nullable=False),
        sa.Column("record_id", sa.Text(), nullable=False),
        sa.Column("record_title", sa.Text(), nullable=False),
        sa.Column("fields", postgresql.JSONB(), nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=False),
        sa.Column("base_version", sa.BigInteger(), nullable=False),
        sa.Column("allow_retired", sa.Boolean(), nullable=False),
        _now_column("created_at"),
        sa.Column("status", sa.Text(), server_default="proposed", nullable=False),
        sa.Column("authority", sa.Text(), server_default="informational", nullable=False),
        sa.Column("proposed_by", sa.Text(), nullable=True),
        sa.Column("owner", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("applicability", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("conflict_note", sa.Text(), nullable=True),
        sa.Column("conflict_kind", sa.Text(), nullable=True),
        sa.Column("conflict_acknowledged_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint("action IN ('update', 'delete')", name="ck_pending_changes_action"),
        sa.CheckConstraint(
            "status IN ('proposed', 'approved', 'deprecated', 'superseded')",
            name="ck_pending_changes_status",
        ),
    )
    op.create_table(
        "seeded",
        sa.Column("record_type", sa.Text(), primary_key=True),
        sa.Column("key", sa.Text(), primary_key=True),
    )
    op.execute(_KEEP_VERSION)


def drop_history_tables(op: Any) -> None:
    op.execute("DROP FUNCTION keep_version()")
    for table in ("seeded", "pending_changes", "record_history"):
        op.drop_table(table)


def track(op: Any, record_type: str, table: str, ignore: Sequence[str] = ("updated_at",)) -> None:
    arguments = ", ".join(f"'{a}'" for a in (record_type, *ignore))
    op.execute(
        f"CREATE TRIGGER keep_version AFTER UPDATE OR DELETE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION keep_version({arguments})"
    )


def untrack(op: Any, table: str) -> None:
    op.execute(f"DROP TRIGGER keep_version ON {table}")
