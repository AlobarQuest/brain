"""Read any registered record type through its SQLAlchemy mapping."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import load_only

from src.core.db import get_session_factory
from src.core.governance import coerce_record_id
from src.core.records import RecordType

PAGE_SIZE = 50
_MAX_INTEGER_ID = 2**31 - 1  # Postgres refuses a larger value for an Integer column
_NEWEST_FIRST = ("created_at", "updated_at")


def columns(model: type) -> dict[str, sa.Column]:
    """Attribute name to column, without embeddings: they are large and unreadable."""
    return {
        attr.key: attr.columns[0]
        for attr in sa.inspect(model).column_attrs
        if not isinstance(attr.columns[0].type, Vector)
    }


def _select(model: type) -> sa.Select:
    return sa.select(model).options(load_only(*(getattr(model, k) for k in columns(model))))


def plain(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value) if isinstance(value, uuid.UUID) else value


def as_dict(row: Any) -> dict[str, Any]:
    """Column name to JSON-ready value."""
    return {col.name: plain(getattr(row, key)) for key, col in columns(type(row)).items()}


def has_status(record: RecordType) -> bool:
    return "status" in columns(record.model)


async def list_records(
    record: RecordType,
    *,
    status: str = "",
    query: str = "",
    page: int = 1,
    page_size: int = PAGE_SIZE,
) -> tuple[list[Any], bool]:
    """One page of rows, newest first, and whether another page follows."""
    model, cols = record.model, columns(record.model)
    stmt = _select(model)
    if status and has_status(record):
        stmt = stmt.where(cols["status"] == status)
    if query:
        text_columns = [c for c in cols.values() if isinstance(c.type, sa.Text)]
        stmt = stmt.where(sa.or_(*(c.icontains(query, autoescape=True) for c in text_columns)))
    order = [cols[name].desc() for name in _NEWEST_FIRST if name in cols][:1]
    stmt = stmt.order_by(*order, sa.inspect(model).primary_key[0].desc())
    async with get_session_factory()() as session:
        rows = (
            (await session.execute(stmt.limit(page_size + 1).offset((page - 1) * page_size)))
            .scalars()
            .all()
        )
    return list(rows[:page_size]), len(rows) > page_size


async def statuses(record: RecordType) -> list[str]:
    if not has_status(record):
        return []
    column = columns(record.model)["status"]
    async with get_session_factory()() as session:
        return list(
            (await session.execute(sa.select(column).distinct().order_by(column))).scalars()
        )


async def with_status(record: RecordType, status: str) -> list[Any]:
    model = record.model
    stmt = _select(model).where(columns(model)["status"] == status).order_by(model.id.desc())
    async with get_session_factory()() as session:
        return list((await session.execute(stmt)).scalars())


def usable_id(model: type, value: Any) -> Any | None:
    """``value`` as the model's primary key, or None when no row could have it."""
    try:
        key = coerce_record_id(model, value)
    except ValueError:
        return None
    return None if isinstance(key, int) and abs(key) > _MAX_INTEGER_ID else key


async def newest_id(model: Any, key: str, value: Any) -> Any | None:
    """The id of the last record saved with this value."""
    stmt = sa.select(model.id).where(columns(model)[key] == value)
    async with get_session_factory()() as session:
        return await session.scalar(stmt.order_by(model.created_at.desc()).limit(1))


async def find(record: RecordType, value: Any, key: str = "id") -> Any | None:
    """The row whose ``key`` column equals ``value``, or None, also for an impossible id."""
    model = record.model
    if key == "id" and (value := usable_id(model, value)) is None:
        return None
    async with get_session_factory()() as session:
        return (
            await session.execute(_select(model).where(columns(model)[key] == value))
        ).scalar_one_or_none()
