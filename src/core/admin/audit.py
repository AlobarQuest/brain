"""The trail of admin writes, kept in each brain's own database.

A row is written before the tool runs and completed after it, so a write interrupted half
way shows up as a row with no outcome.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import TIMESTAMP, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.core.db import get_session_factory
from src.core.records import RecordType

logger = logging.getLogger(__name__)

_JSON = sa.JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")


class Base(DeclarativeBase):
    """Separate metadata, because the brains don't share one (see src/brains/code/models.py)."""


class AdminLog(Base):
    __tablename__ = "admin_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    tool: Mapped[str] = mapped_column(Text, nullable=False)
    record_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    record_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)  # None: never finished
    arguments: Mapped[dict] = mapped_column(_JSON, nullable=False)
    before: Mapped[dict | None] = mapped_column(_JSON, nullable=True)
    result: Mapped[dict | None] = mapped_column(_JSON, nullable=True)


RECORD = RecordType(
    AdminLog,
    lambda r: f"{r.tool} {r.record_type or ''} {r.record_id or ''}: {r.outcome or 'unfinished'}",
    lambda r: None,
)


async def begin(
    tool: str,
    record_type: str | None,
    record_id: str | None,
    arguments: dict[str, Any],
    before: dict[str, Any] | None,
) -> int:
    entry = AdminLog(
        tool=tool,
        record_type=record_type,
        record_id=record_id,
        arguments=arguments,
        before=before,
    )
    async with get_session_factory()() as session:
        session.add(entry)
        await session.commit()
        return entry.id


async def finish(
    entry_id: int, ok: bool, result: dict[str, Any], added_id: Any | None = None
) -> None:
    """Record the outcome, and the id of a record that the tool added."""
    async with get_session_factory()() as session:
        entry = await session.get_one(AdminLog, entry_id)
        entry.outcome = "ok" if ok else "failed"
        entry.result = result
        added_id = result.get("id", added_id)
        if entry.record_id is None and added_id is not None:
            entry.record_id = str(added_id)
        await session.commit()
        # WARNING because nothing configures logging and INFO is dropped.
        logger.warning(
            "admin write: tool=%s record_type=%s id=%s outcome=%s log=%s",
            entry.tool,
            entry.record_type,
            entry.record_id,
            entry.outcome,
            entry_id,
        )
