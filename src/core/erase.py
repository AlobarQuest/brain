"""Remove a record for good, with every copy of its text that this database holds.

For a secret or private text captured by mistake. Only the admin screen offers it. It can't be
undone. Database backups keep their copies until they expire.
"""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import record_versions as versions
from src.core.admin.audit import AdminLog
from src.core.changes import CHANGE_TYPE, PendingChange
from src.core.db import get_session_factory
from src.core.history import RecordHistory
from src.core.record_service import RecordId, RecordService, reported
from src.core.records import RecordError, RecordType

# A log entry about another record is cleared only when it holds a text at least this long, so
# that a short value that both records happen to share doesn't clear it.
_MIN_TEXT = 40


def _texts(record: RecordType, entry: RecordHistory) -> set[str]:
    values = versions.editable(record, entry.snapshot).values()
    return {v for v in values if isinstance(v, str) and v.strip()}


async def _group(
    session: AsyncSession, service: RecordService, record_type: str, id: Any
) -> list[RecordHistory]:
    """Every version of the record, and of the records that a delete takes along with it."""
    own = RecordHistory.record_type == record_type, RecordHistory.record_id == str(id)
    entries = list(await session.scalars(sa.select(RecordHistory).where(*own)))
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
    session: AsyncSession, names: set[tuple[str, str]], change_ids: list[int], texts: set[str]
) -> None:
    """Empty the admin log entries about these records. What was done, and when, stays."""
    whole = sa.func.concat(
        sa.cast(AdminLog.arguments, sa.Text),
        sa.cast(AdminLog.before, sa.Text),
        sa.cast(AdminLog.result, sa.Text),
    )
    about = [
        sa.tuple_(AdminLog.record_type, AdminLog.record_id).in_(
            [*names, *((CHANGE_TYPE, str(i)) for i in change_ids)]
        )
    ]
    # As the text appears inside a JSON string.
    for text in texts:
        holds = sa.func.strpos(whole, json.dumps(text, ensure_ascii=False)[1:-1]) > 0
        if len(text) < _MIN_TEXT:  # a tool that returns no id logs its record under none
            types = {record_type for record_type, _ in names}
            holds &= AdminLog.record_id.is_(None) & AdminLog.record_type.in_(types)
        about.append(holds)
    await session.execute(
        sa.update(AdminLog).where(sa.or_(*about)).values(arguments={}, before=None, result=None)
    )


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
            if last is None:
                raise
            row_id = versions.id_of(record, last)
        entries = await _group(session, service, record_type, row_id)
        names = {(e.record_type, e.record_id) for e in entries}
        keyed = {
            (e.record_type, str(e.snapshot[versions.column_names(kind.model)[kind.key]]))
            for e in entries
            if (kind := service.records[e.record_type]).key != "id"
        }
        texts = set[str]().union(*(_texts(service.records[e.record_type], e) for e in entries))
        about = sa.tuple_(PendingChange.record_type, PendingChange.record_id).in_(names)
        change_ids = list(
            await session.scalars(sa.delete(PendingChange).where(about).returning(PendingChange.id))
        )
        await _clear_log(session, names | keyed, change_ids, texts)
        await session.execute(
            sa.delete(RecordHistory).where(
                sa.tuple_(RecordHistory.record_type, RecordHistory.record_id).in_(names)
            )
        )
        await session.commit()
    return {"erased": True, "record_type": record_type, "id": row_id, "records": len(names)}
