"""Read saved versions, and turn a snapshot back into a row.

A snapshot is ``to_jsonb`` of the whole row, keyed by column name. Postgres converts it back with
``jsonb_populate_record``, so every type survives, embeddings included.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import record_store as store
from src.core.history import RecordHistory
from src.core.records import RecordError, RecordType

_CHANGES = {"UPDATE": "updated", "DELETE": "deleted"}


def column_names(model: type) -> dict[str, str]:
    """Attribute name to column name, embeddings included."""
    return {attr.key: attr.columns[0].name for attr in sa.inspect(model).column_attrs}


def id_of(record: RecordType, entry: RecordHistory) -> int | str:
    """The record's id as callers see it: a number, or a UUID as text."""
    value = store.usable_id(record.model, entry.record_id)
    return value if isinstance(value, int) else entry.record_id


def readable(record: RecordType, snapshot: dict[str, Any]) -> dict[str, Any]:
    """A snapshot without its embedding."""
    shown = {c.name for c in store.columns(record.model).values()}
    return {k: v for k, v in snapshot.items() if k in shown}


async def current(session: AsyncSession, record: RecordType, id: Any) -> dict[str, Any] | None:
    table = sa.inspect(record.model).local_table
    snapshot = await session.scalar(
        sa.text(f"SELECT to_jsonb(t) FROM {table.name} t WHERE t.id::text = :id"), {"id": str(id)}
    )
    return None if snapshot is None else readable(record, snapshot)


def row_of(record: RecordType, snapshot: dict[str, Any]) -> SimpleNamespace:
    """A snapshot with the attributes that a type's title and summary read."""
    names = column_names(record.model)
    return SimpleNamespace(**{k: snapshot.get(c) for k, c in names.items()})


def title(record: RecordType, entry: RecordHistory) -> str:
    return record.title(row_of(record, entry.snapshot))


def describe(entry: RecordHistory) -> dict[str, Any]:
    return {
        "version": entry.id,
        "change": _CHANGES[entry.op],
        "at": entry.at.isoformat(),
        "by": entry.actor,
    }


def editable(record: RecordType, snapshot: dict[str, Any]) -> dict[str, Any]:
    names = column_names(record.model)
    return {k: snapshot.get(names[k]) for k in record.editable}


def with_values_of(
    record: RecordType, snapshot: dict[str, Any], older: dict[str, Any]
) -> dict[str, Any]:
    """``snapshot`` with the editable and derived values of ``older``, and its own status."""
    names = column_names(record.model)
    wanted = {names[k] for k in (*record.editable, *record.derived)}
    return snapshot | {k: v for k, v in older.items() if k in wanted}


async def of_record(
    session: AsyncSession, record_type: str, row_id: Any, limit: int
) -> list[RecordHistory]:
    stmt = (
        sa.select(RecordHistory)
        .where(RecordHistory.record_type == record_type, RecordHistory.record_id == str(row_id))
        .order_by(RecordHistory.id.desc())
        .limit(limit)
    )
    return list(await session.scalars(stmt))


async def named(
    session: AsyncSession, record_type: str, row_id: Any, version: int
) -> RecordHistory:
    """The version a caller asked for. It has to belong to the record they named."""
    entry = await session.scalar(
        sa.select(RecordHistory).where(
            RecordHistory.id == version,
            RecordHistory.record_type == record_type,
            RecordHistory.record_id == str(row_id),
        )
    )
    if entry is None:
        raise RecordError("version_not_found", version=version, hint="history lists the versions")
    return entry


def _deleted(record_type: str, record: RecordType) -> sa.Select:
    """The last version of each record that isn't in its table any more."""
    live = sa.select(record.model.id).where(
        sa.cast(record.model.id, sa.Text) == RecordHistory.record_id
    )
    newest = (
        sa.select(sa.func.max(RecordHistory.id))
        .where(
            RecordHistory.record_type == record_type,
            RecordHistory.op == "DELETE",
            ~live.exists(),
        )
        .group_by(RecordHistory.record_id)
    )
    return (
        sa.select(RecordHistory)
        .where(RecordHistory.id.in_(newest))
        .order_by(RecordHistory.id.desc())
    )


async def deleted(
    session: AsyncSession, record_type: str, record: RecordType, limit: int
) -> list[RecordHistory]:
    return list(await session.scalars(_deleted(record_type, record).limit(limit)))


async def last_deleted(
    session: AsyncSession, record_type: str, record: RecordType, id: int | str
) -> RecordHistory | None:
    """The deleted record that ``id`` names, by its id first and then by its natural key."""
    stmt = _deleted(record_type, record).limit(1)
    if (row_id := store.usable_id(record.model, id)) is not None:
        entry = await session.scalar(stmt.where(RecordHistory.record_id == str(row_id)))
        if entry is not None:
            return entry
    if record.key == "id":
        return None
    key = column_names(record.model)[record.key]
    return await session.scalar(
        stmt.where(RecordHistory.snapshot[key].astext == record.stored_key(id))
    )


def references(records: dict[str, RecordType], model: type) -> Iterator[tuple[str, sa.ForeignKey]]:
    """Each foreign key in another record type that points at ``model``."""
    table = sa.inspect(model).local_table
    for name, record in records.items():
        other = sa.inspect(record.model).local_table
        if other is not table:
            yield from ((name, key) for key in other.foreign_keys if key.column.table is table)


async def blocking(
    session: AsyncSession, records: dict[str, RecordType], row: Any
) -> dict[str, int]:
    """How many records of each type refer to ``row`` and stop it from being deleted."""
    counts = {}
    for name, key in references(records, type(row)):
        if key.ondelete == "CASCADE":
            continue
        value = getattr(row, key.column.name)
        stmt = sa.select(sa.func.count()).select_from(key.parent.table).where(key.parent == value)
        if count := await session.scalar(stmt):
            counts[name] = count
    return counts


async def deleted_along(session: AsyncSession, version: int) -> dict[str, int]:
    """How many records of each type this transaction deleted besides ``version``."""
    rows = await session.execute(
        sa.select(RecordHistory.record_type, sa.func.count())
        .where(RecordHistory.tx == sa.func.txid_current(), RecordHistory.id != version)
        .group_by(RecordHistory.record_type)
    )
    return {name: count for name, count in rows}


async def along_with(
    session: AsyncSession, records: dict[str, RecordType], record: RecordType, last: RecordHistory
) -> list[RecordHistory]:
    """The versions of records that went because ``last``, which they refer to, was deleted."""
    entries: list[RecordHistory] = []
    for name, key in references(records, record.model):
        if key.ondelete != "CASCADE":
            continue
        entries += await session.scalars(
            sa.select(RecordHistory)
            .where(
                RecordHistory.tx == last.tx,
                RecordHistory.op == "DELETE",
                RecordHistory.record_type == name,
                RecordHistory.snapshot[key.parent.name].astext
                == str(last.snapshot[key.column.name]),
            )
            .order_by(RecordHistory.id)
        )
    return entries


def _populated(record: RecordType, snapshot: dict[str, Any]) -> tuple[list[sa.Column], str]:
    """The table's columns that the snapshot holds, and the SQL that reads them from it."""
    table = sa.inspect(record.model).local_table
    known = [c for c in table.columns if c.name in snapshot]
    names = ", ".join(f'"{c.name}"' for c in known)
    return known, f"SELECT {names} FROM jsonb_populate_record(NULL::{table.name}, :snapshot)"


async def values(
    session: AsyncSession, record: RecordType, snapshot: dict[str, Any]
) -> dict[str, Any]:
    """Attribute name to Python value, for the columns that the snapshot holds."""
    known, select = _populated(record, snapshot)
    stmt = (
        sa.text(select)
        .bindparams(sa.bindparam("snapshot", snapshot, JSONB))
        .columns(*(sa.column(c.name, c.type) for c in known))
    )
    row = (await session.execute(stmt)).mappings().one()
    names = column_names(record.model)
    return {attr: row[name] for attr, name in names.items() if name in row}


async def insert(session: AsyncSession, record: RecordType, snapshot: dict[str, Any]) -> None:
    """Put the row back as it was. A column added since then takes its default."""
    known, select = _populated(record, snapshot)
    table = sa.inspect(record.model).local_table
    names = ", ".join(f'"{c.name}"' for c in known)
    await session.execute(
        sa.text(f"INSERT INTO {table.name} ({names}) {select}").bindparams(
            sa.bindparam("snapshot", snapshot, JSONB)
        )
    )
