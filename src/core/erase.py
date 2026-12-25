"""Remove a record for good, with every copy of its text that this database holds.

For a secret or private text captured by mistake. Only the admin screen offers it. It can't be
undone. Database backups keep their copies until they expire.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import record_versions as versions
from src.core.admin.audit import AdminLog
from src.core.changes import CHANGE_TYPE, PendingChange
from src.core.db import get_session_factory
from src.core.history import RecordHistory
from src.core.record_service import RecordId, RecordService, reported, texts_in
from src.core.records import RecordError, RecordType

# A log entry about another record is cleared only when it holds a text at least this long, so
# that a short value that both records happen to share doesn't clear it.
_MIN_TEXT = 40


def _plain(text: str) -> str:
    """With single spaces, because onboarding rebuilds the space between paragraphs."""
    return " ".join(text.split())


def _texts(record: RecordType, snapshot: dict[str, Any]) -> tuple[set[str], set[str]]:
    """The long texts of a version, and its short title and summary."""
    values = versions.editable(record, snapshot).values()
    texts = {_plain(v) for v in values if isinstance(v, str) and v.strip()}
    row = versions.row_of(record, snapshot)
    named = {_plain(v) for v in (record.title(row), record.summary(row)) if v}
    long = {t for t in texts if len(t) >= _MIN_TEXT}
    return long, (texts - long) & named


def _about(names: Iterable[tuple[str, str]]) -> sa.ColumnElement[bool]:
    return sa.tuple_(AdminLog.record_type, AdminLog.record_id).in_(list(names))


async def has_traces(record_type: str, id: Any) -> bool:
    """Whether the log still holds what a record said, after its versions were purged."""
    async with get_session_factory()() as session:
        return await _has_traces(session, record_type, id)


async def _has_traces(session: AsyncSession, record_type: str, id: Any) -> bool:
    # An erase logs the id it was given, so its own entry isn't a trace.
    held = sa.select(AdminLog.id).where(
        _about([(record_type, str(id))]), AdminLog.tool != "erase", AdminLog.arguments != {}
    )
    return await session.scalar(held.limit(1)) is not None


async def _group(
    session: AsyncSession, service: RecordService, record_type: str, id: Any
) -> list[RecordHistory]:
    """Every version of the record, and of the records that a delete takes along with it."""
    own = RecordHistory.record_type == record_type, RecordHistory.record_id == str(id)
    entries = list(await session.scalars(sa.select(RecordHistory).where(*own)))
    if not entries:
        return []
    snapshot = max(entries, key=lambda e: e.id).snapshot
    for name, key in versions.references(service.records, service.records[record_type].model):
        if key.ondelete == "CASCADE":
            column = RecordHistory.snapshot[key.parent.name].astext
            entries += await session.scalars(
                sa.select(RecordHistory).where(
                    RecordHistory.record_type == name,
                    column == str(snapshot[key.column.name]),
                )
            )
    return entries


async def _clear_log(
    session: AsyncSession, names: set[tuple[str, str]], long: set[str], short: set[str]
) -> None:
    """Empty the admin log entries about these records, and those that hold a text of theirs.
    What was done, and when, stays."""
    empty = {"arguments": {}, "before": None, "result": None}
    await session.execute(sa.update(AdminLog).where(_about(names)).values(empty))
    types = {record_type for record_type, _ in names}
    holding = []
    for entry in await session.scalars(sa.select(AdminLog).where(AdminLog.arguments != {})):
        logged = {_plain(t) for t in texts_in([entry.arguments, entry.before, entry.result])}
        # A refused add has no id, so it's matched by its title too.
        refused = entry.record_id is None and entry.record_type in types
        if any(t in held for t in long for held in logged) or (refused and short & logged):
            holding.append(entry.id)
    await session.execute(sa.update(AdminLog).where(AdminLog.id.in_(holding)).values(empty))


@reported
async def erase(service: RecordService, record_type: str, id: RecordId) -> dict:
    record = service.record_type(record_type)
    async with get_session_factory()() as session:
        try:
            row_id: Any = (await service.write_delete(session, record_type, id))["id"]
        except RecordError as exc:
            if exc.payload["error"] != "not_found":
                raise
            last = await versions.last_deleted(session, record_type, record, id)
            if last is not None:
                row_id = versions.id_of(record, last)
            elif await _has_traces(session, record_type, id):
                row_id = id
            else:
                raise
        entries = await _group(session, service, record_type, row_id)
        names = {(record_type, str(row_id)), *((e.record_type, e.record_id) for e in entries)}
        keyed = {
            (e.record_type, str(e.snapshot[versions.column_names(kind.model)[kind.key]]))
            for e in entries
            if (kind := service.records[e.record_type]).key != "id"
        }
        found = [_texts(service.records[e.record_type], e.snapshot) for e in entries]
        long = set[str]().union(*(texts for texts, _ in found))
        short = set[str]().union(*(texts for _, texts in found))
        about = sa.tuple_(PendingChange.record_type, PendingChange.record_id).in_(names)
        change_ids = list(
            await session.scalars(sa.delete(PendingChange).where(about).returning(PendingChange.id))
        )
        changes = {(CHANGE_TYPE, str(i)) for i in change_ids}
        await _clear_log(session, names | keyed | changes, long, short)
        await session.execute(
            sa.delete(RecordHistory).where(
                sa.tuple_(RecordHistory.record_type, RecordHistory.record_id).in_(names)
            )
        )
        await session.commit()
    return {"erased": True, "record_type": record_type, "id": row_id, "records": len(names)}
