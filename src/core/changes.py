"""Updates and deletes that wait for approval.

A caller without the approver key can propose one. The live record doesn't change until a
reviewer approves it, through the same ``approve`` and ``reject`` tools as any other record.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import TIMESTAMP, BigInteger, Text, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.core import record_store as store
from src.core.address_guard import retired_note
from src.core.db import get_session_factory
from src.core.governance import (
    ACK_REQUIRED_KINDS,
    APPROVER_IDENTITY,
    CONFLICT_RETIRED_ADDRESS,
    JSON,
    STATUS_APPROVED,
    STATUS_PROPOSED,
    GovernanceMixin,
    mark_rejected,
    require_approver,
)
from src.core.history import caller
from src.core.record_service import RecordId, RecordService, edit_model, enrich, plain_id, reported
from src.core.records import RecordError, RecordType

CHANGE_TYPE = "change"


class Base(DeclarativeBase):
    """Separate metadata, because the brains don't share one (see src/brains/code/models.py)."""


class PendingChange(Base, GovernanceMixin):
    __tablename__ = "pending_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)  # update or delete
    record_type: Mapped[str] = mapped_column(Text, nullable=False)
    record_id: Mapped[str] = mapped_column(Text, nullable=False)
    record_title: Mapped[str] = mapped_column(Text, nullable=False)
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)  # what an update sets
    before: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    # The record's newest version when this was proposed. A newer one means it changed since.
    base_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    allow_retired: Mapped[bool] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


def _summary(change: PendingChange) -> str:
    if change.action == "delete":
        return "\n".join(f"{k}: {v}" for k, v in change.before.items() if v not in (None, "", []))
    return "\n\n".join(
        f"{name}\nOld: {change.before.get(name)}\nNew: {value}"
        for name, value in change.fields.items()
    )


CHANGE = RecordType(
    PendingChange,
    lambda c: f"{c.action.capitalize()} {c.record_type}: {c.record_title}",
    _summary,
)


class Changes:
    """The pending changes of one brain."""

    def __init__(self, service: RecordService) -> None:
        self._service = service

    @reported
    async def propose_update(
        self, record_type: str, id: RecordId, fields: dict[str, Any], *, allow_retired: bool = False
    ) -> dict:
        async with get_session_factory()() as session:
            row = await self._service.resolve(session, record_type, id)
            # Read before the values, so that an edit made in between counts as a newer one.
            base = await self._service.latest_version(session, record_type, row.id)
        edit = await self._service.plan_update(record_type, plain_id(row.id), fields, allow_retired)
        if not edit.changed:
            return edit.unchanged()
        async with get_session_factory()() as session:
            await self._service.write_update(session, edit, {})  # finds what would refuse it
            await session.rollback()
        new = edit_model(edit.record).model_validate(edit.changed)
        change = PendingChange(
            action="update",
            record_type=record_type,
            record_id=str(edit.id),
            record_title=edit.record.title(edit.row),
            fields=new.model_dump(mode="json", exclude_unset=True),
            before={k: store.plain(getattr(edit.row, k)) for k in edit.changed},
            base_version=base,
            allow_retired=allow_retired,
        )
        if edit.hits.any_retired:
            change.conflict_kind = CONFLICT_RETIRED_ADDRESS
            change.conflict_note = retired_note(edit.hits)
        return await self._save(change, edit.id)

    @reported
    async def propose_delete(self, record_type: str, id: RecordId) -> dict:
        record = self._service.record_type(record_type)
        async with get_session_factory()() as session:
            row = await self._service.resolve(session, record_type, id, lock=True)
            row_id = plain_id(row.id)
            change = PendingChange(
                action="delete",
                record_type=record_type,
                record_id=str(row_id),
                record_title=record.title(row),
                fields={},
                before={k: store.plain(getattr(row, k)) for k in record.editable},
                base_version=await self._service.latest_version(session, record_type, row.id),
                allow_retired=False,
            )
            tried = await self._service.write_delete(session, record_type, change.record_id)
            await session.rollback()
        for name, count in tried.get("also_deleted", {}).items():
            change.record_title += f", with {count} {name}"
        return await self._save(change, row_id)

    async def _save(self, change: PendingChange, id: RecordId) -> dict:
        change.proposed_by = caller.get()
        async with get_session_factory()() as session:
            session.add(change)
            await session.commit()
            return {
                "pending": True,
                "change_id": change.id,
                "record_type": change.record_type,
                "id": id,
                "hint": "the record stays as it is until a reviewer approves this change",
            }

    async def _open(self, session: AsyncSession, id: RecordId, *, lock: bool = False) -> Any:
        """The change, if it still waits for a decision."""
        key = store.usable_id(PendingChange, id)
        change = (
            await session.get(PendingChange, key, with_for_update=lock or None)
            if key is not None
            else None
        )
        if change is None:
            raise RecordError("not_found", record_type=CHANGE_TYPE, id=id)
        if change.status != STATUS_PROPOSED:
            raise RecordError("already_decided", record_type=CHANGE_TYPE, id=id)
        return change

    @reported
    async def approve(
        self, id: RecordId, acknowledge: bool = False, reviewed_by: str | None = None
    ) -> dict:
        """Apply a change and mark it approved, both or neither."""
        if not require_approver():
            raise RecordError("not_authorized", hint="approval requires the approver key")
        async with get_session_factory()() as session:
            change = await self._open(session, id)
        if change.conflict_kind in ACK_REQUIRED_KINDS and not acknowledge:
            raise RecordError("conflict_unacknowledged", conflict_note=change.conflict_note)
        edit, search_data = None, {}
        if change.action == "update":
            edit = await self._service.plan_update(
                change.record_type, change.record_id, change.fields, change.allow_retired
            )
            search_data = await enrich(edit) if edit.changed else {}
        async with get_session_factory()() as session:
            change = await self._open(session, id, lock=True)
            row = await self._service.resolve(
                session, change.record_type, change.record_id, lock=True
            )
            if not acknowledge and await self._moved(session, change, row):
                raise RecordError(
                    "conflict_unacknowledged",
                    conflict_note="the record changed after this change was proposed",
                )
            if edit is None:
                applied = await self._service.write_delete(
                    session, change.record_type, change.record_id
                )
            else:
                applied = await self._service.write_update(session, edit, search_data)
            now = datetime.now(UTC)
            change.status = STATUS_APPROVED
            change.reviewed_by = (reviewed_by or "").strip() or APPROVER_IDENTITY
            change.reviewed_at = now
            if acknowledge:
                change.conflict_acknowledged_at = now
            await session.commit()
        return {
            "approved": True,
            "record_type": CHANGE_TYPE,
            "id": id,
            "status": STATUS_APPROVED,
            "applied": applied,
        }

    @reported
    async def reject(self, id: RecordId, reason: str, reviewed_by: str | None = None) -> dict:
        if not require_approver():
            raise RecordError("not_authorized")
        async with get_session_factory()() as session:
            mark_rejected(await self._open(session, id, lock=True), reason, reviewed_by)
            await session.commit()
        return {"rejected": True, "record_type": CHANGE_TYPE, "id": id}

    async def has_moved(self, change: PendingChange) -> bool:
        """Whether the record changed or went after the change was proposed."""
        async with get_session_factory()() as session:
            try:
                row = await self._service.resolve(session, change.record_type, change.record_id)
            except RecordError:
                return True
            return await self._moved(session, change, row)

    async def _moved(self, session: AsyncSession, change: PendingChange, row: Any) -> bool:
        newest = await self._service.latest_version(session, change.record_type, row.id)
        # The versions that show a change may be purged by now, so compare the values too.
        return newest > change.base_version or any(
            store.plain(getattr(row, name)) != value for name, value in change.before.items()
        )
