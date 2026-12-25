"""Load each starter record once, so that an edited or deleted one doesn't come back."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy import Text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Separate metadata, because the brains don't share one (see src/brains/code/models.py)."""


class Seeded(Base):
    """A starter record that was loaded, by the title, text, or slug it has in the seed file."""

    __tablename__ = "seeded"

    record_type: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)


async def take_unseeded(
    session: AsyncSession,
    record_type: str,
    items: list[dict[str, Any]],
    key: str,
    *,
    force: bool = False,
) -> list[dict[str, Any]]:
    """The starter records not loaded before, or all of them with ``force``. Lists every one as
    loaded, in the caller's transaction."""
    loaded = set(
        await session.scalars(sa.select(Seeded.key).where(Seeded.record_type == record_type))
    )
    new = [item for item in items if item[key] not in loaded]
    if new:
        rows = [{"record_type": record_type, "key": item[key]} for item in new]
        await session.execute(insert(Seeded).values(rows).on_conflict_do_nothing())
    return items if force else new
