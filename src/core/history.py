"""Old versions of records.

A Postgres trigger on each record table writes them (see ``history_ddl``), in the same
transaction as the change, so every write path is covered, bulk updates included.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy import TIMESTAMP, BigInteger, Text, event, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

logger = logging.getLogger("uvicorn.error")

ACTOR_SYSTEM = "system"
ACTOR_APPROVER = "approver key"
ACTOR_CONTRIBUTOR = "contributor key"
ACTOR_ADMIN = "admin screen"

# Who is writing. The key middleware and the admin tool runner set it. A key can't tell Devon
# from an agent that holds the same key, so this names the way in, not a person.
caller: ContextVar[str] = ContextVar("caller", default=ACTOR_SYSTEM)


@contextmanager
def acting_as(actor: str) -> Iterator[None]:
    """Record writes in this block, and in tasks started from it, as made by ``actor``."""
    token = caller.set(actor)
    try:
        yield
    finally:
        caller.reset(token)


PURGE_INTERVAL_S = 24 * 60 * 60


class Base(DeclarativeBase):
    """Separate metadata, because the brains don't share one (see src/brains/code/models.py)."""


class RecordHistory(Base):
    """A row as it was before an update or a delete. ``id`` is the version callers name."""

    __tablename__ = "record_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    record_type: Mapped[str] = mapped_column(Text, nullable=False)
    record_id: Mapped[str] = mapped_column(Text, nullable=False)
    op: Mapped[str] = mapped_column(Text, nullable=False)  # UPDATE or DELETE
    tx: Mapped[int] = mapped_column(BigInteger, nullable=False)  # rows deleted together share it
    actor: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class TrackedSession(Session):
    """Tells Postgres who is writing at the start of every transaction."""


@event.listens_for(TrackedSession, "after_begin")
def _name_the_caller(_session: Session, _transaction: Any, connection: sa.Connection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(
            sa.text("SELECT set_config('brain.actor', :actor, true)"), {"actor": caller.get()}
        )


async def purge(session: AsyncSession, days: int) -> int:
    """Remove versions replaced or deleted more than ``days`` ago. Returns how many."""
    removed = await session.scalars(
        sa.delete(RecordHistory)
        .where(RecordHistory.at < datetime.now(UTC) - timedelta(days=days))
        .returning(RecordHistory.id)
    )
    return len(removed.all())


async def purge_daily(sessions: async_sessionmaker, days: int) -> None:
    """Purge now and once a day, until cancelled. A failure is logged and retried next time."""
    while True:
        try:
            async with sessions() as session:
                removed = await purge(session, days)
                await session.commit()
            logger.info("history: purged %s versions older than %s days", removed, days)
        except Exception:
            logger.exception("history: the purge failed")
        await asyncio.sleep(PURGE_INTERVAL_S)
