"""Find and change any registered record, the same way in every brain.

Every method returns what the caller gets back. A refused write returns ``{"error": ...}`` and
changes nothing. Old versions are kept by the database (see ``src.core.history``).
"""

from __future__ import annotations

import functools
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, get_args, get_type_hints

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError, create_model
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import record_store as store
from src.core import record_versions as versions
from src.core.address_guard import AddressBook, AddressHits, hint_only, refusal, scan
from src.core.db import get_session_factory
from src.core.governance import find_conflicts
from src.core.history import RecordHistory, caller
from src.core.records import RecordError, RecordType

logger = logging.getLogger(__name__)

AddressBookSource = Callable[[], Awaitable[AddressBook | None]]
RecordId = int | str

MAX_FOUND = 100
_SUMMARY_MAX = 300
_REQUIRED_TEXT = Annotated[str, StringConstraints(pattern=r"\S")]

# Postgres SQLSTATE codes
_FOREIGN_KEY, _UNIQUE, _CHECK = "23503", "23505", "23514"


@functools.cache
def edit_model(record: RecordType) -> type[BaseModel]:
    """What an update of this type accepts: each editable field, with its column's type."""
    hints = get_type_hints(record.model)
    columns = sa.inspect(record.model).columns
    fields: dict[str, Any] = {}
    for name in record.editable:
        (python_type,) = get_args(hints[name])
        required_text = python_type is str and not columns[name].nullable
        fields[name] = (_REQUIRED_TEXT if required_text else python_type, None)
    return create_model(
        f"{record.model.__name__}Edit", __config__=ConfigDict(extra="forbid"), **fields
    )


def _checked(record: RecordType, fields: dict[str, Any]) -> dict[str, Any]:
    if not fields:
        raise RecordError("no_fields", editable=list(record.editable))
    try:
        return edit_model(record).model_validate(fields).model_dump(exclude_unset=True)
    except ValidationError as exc:
        problems = {".".join(map(str, e["loc"])): e["msg"] for e in exc.errors()}
        raise RecordError(
            "invalid_fields", fields=problems, editable=list(record.editable)
        ) from exc


@dataclass(frozen=True)
class Edit:
    """A checked update: the record as it was read, and the values that differ."""

    record_type: str
    record: RecordType
    row: Any
    changed: dict[str, Any]
    hits: AddressHits

    @property
    def id(self) -> RecordId:
        return plain_id(self.row.id)

    def unchanged(self) -> dict:
        return {"updated": False, "record_type": self.record_type, "id": self.id}


async def enrich(edit: Edit) -> dict[str, Any]:
    """The embedding and metadata for the new text, for a type that has them."""
    if edit.record.enrich is None:
        return {}
    try:
        return await edit.record.enrich(edit.changed)
    except RecordError:
        raise
    except Exception as exc:
        logger.exception("could not build the search data for a changed record")
        raise RecordError("embedding_failed", hint="nothing was changed; try again") from exc


def texts_in(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            yield from texts_in(item)


def reported[**P](method: Callable[P, Awaitable[dict]]) -> Callable[P, Awaitable[dict]]:
    @functools.wraps(method)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> dict:
        try:
            return await method(*args, **kwargs)
        except RecordError as exc:
            return exc.payload

    return wrapper


async def explain(exc: IntegrityError, model: type, row_id: Any, values: dict[str, Any]) -> None:
    """Raise the RecordError that says which value the database refused, or return."""
    refused = getattr(exc.orig, "__cause__", None)  # asyncpg's own error, with the detail
    code = getattr(refused, "sqlstate", None)
    detail = getattr(refused, "detail", None) or ""
    named = re.match(r"Key \((.+?)\)=", detail)
    fields = [c.strip() for c in named[1].split(",")] if named else []
    if code == _UNIQUE:
        other = await _holder(model, row_id, {c: values[c] for c in fields if c in values})
        raise RecordError(
            "duplicate", fields=fields, id=other if other is None else plain_id(other)
        ) from exc
    if code == _FOREIGN_KEY:
        in_use = "still referenced" in detail
        raise RecordError("in_use" if in_use else "unknown_reference", fields=fields) from exc
    if code == _CHECK:
        constraint = getattr(refused, "constraint_name", None)
        raise RecordError("invalid_value", constraint=constraint) from exc


async def _holder(model: type, row_id: Any, values: dict[str, Any]) -> Any | None:
    """The id of the other row that holds ``values``."""
    if not values:
        return None
    table = sa.inspect(model).local_table
    same = [table.c[name] == value for name, value in values.items()]
    async with get_session_factory()() as session:
        return await session.scalar(sa.select(table.c.id).where(*same, table.c.id != row_id))


def plain_id(value: Any) -> RecordId:
    return value if isinstance(value, int) else str(value)


class RecordService:
    def __init__(self, records: dict[str, RecordType], address_book: AddressBookSource) -> None:
        self.records = records
        self._address_book = address_book

    def record_type(self, name: str) -> RecordType:
        if name not in self.records:
            raise RecordError("unknown_record_type", allowed=list(self.records))
        return self.records[name]

    async def resolve(
        self,
        session: AsyncSession,
        record_type: str,
        id: RecordId,
        *,
        lock: bool = False,
        by_key: bool = False,
    ) -> Any:
        """The row a caller named by its id or its natural key. Raises ``not_found``.
        An id wins over a key that looks like one. ``by_key`` allows only the natural key."""
        record = self.record_type(record_type)
        model = record.model
        row = None
        if not by_key and (key := store.usable_id(model, id)) is not None:
            row = await session.get(model, key, with_for_update=lock or None)
        if row is None and record.key != "id":
            stmt = sa.select(model).where(getattr(model, record.key) == record.stored_key(id))
            row = await session.scalar(stmt.with_for_update() if lock else stmt)
        if row is None:
            raise RecordError("not_found", record_type=record_type, id=id)
        return row

    @reported
    async def find(self, record_type: str, text: str = "", limit: int = 20) -> dict:
        record = self.record_type(record_type)
        rows, _ = await store.list_records(
            record, query=text, page_size=max(1, min(limit, MAX_FOUND))
        )
        return {"records": [self._entry(record, row) for row in rows]}

    def _entry(self, record: RecordType, row: Any) -> dict:
        entry = {"id": plain_id(row.id), "title": record.title(row)}
        if record.key != "id":
            entry[record.key] = getattr(row, record.key)
        if store.has_status(record):
            entry["status"] = row.status
        return entry | {"summary": (record.summary(row) or "")[:_SUMMARY_MAX]}

    async def _guard(
        self, record: RecordType, values: dict[str, Any], allow_retired: bool
    ) -> AddressHits:
        """Refuse values that name a retired host address, unless the caller allows it."""
        if not record.guard_addresses:
            return AddressHits((), ())
        hits = scan(texts_in(values), await self._address_book())
        if hits.any_retired and not allow_retired:
            raise RecordError(**refusal(hits))
        return hits

    async def plan_update(
        self, record_type: str, id: RecordId, fields: dict[str, Any], allow_retired: bool
    ) -> Edit:
        """Check an update without writing it. Raises when the update can't be made."""
        record = self.record_type(record_type)
        wanted = _checked(record, fields)
        async with get_session_factory()() as session:
            row = await self.resolve(session, record_type, id)
        changed = {k: v for k, v in wanted.items() if getattr(row, k) != v}
        hits = await self._guard(record, changed, allow_retired)
        return Edit(record_type, record, row, changed, hits)

    @reported
    async def update(
        self,
        record_type: str,
        id: RecordId,
        fields: dict[str, Any],
        *,
        allow_retired: bool = False,
    ) -> dict:
        edit = await self.plan_update(record_type, id, fields, allow_retired)
        if not edit.changed:
            return edit.unchanged()
        search_data = await enrich(edit)
        async with get_session_factory()() as session:
            result = await self.write_update(session, edit, search_data)
            await session.commit()
        return result

    async def write_update(
        self, session: AsyncSession, edit: Edit, search_data: dict[str, Any]
    ) -> dict:
        """Make a planned update. The caller commits."""
        record, changed = edit.record, edit.changed
        row = await self.resolve(session, edit.record_type, edit.id, lock=True)
        values = changed | search_data
        if record.prepare:
            values |= await record.prepare(session, row, changed)
        changed = {k: values[k] for k in changed if getattr(row, k) != values[k]}
        if not changed:  # another caller got there first, or prepare undid it
            return edit.unchanged()
        await self._refuse_duplicate_check(session, record, row.id, changed.get("check"))
        await self._write(session, record, row, values)
        return {
            "updated": True,
            "record_type": edit.record_type,
            "id": edit.id,
            "changed": list(changed),
            "replaced_version": await self.latest_version(session, edit.record_type, row.id),
            **hint_only(edit.hits),
        }

    async def _write(
        self, session: AsyncSession, record: RecordType, row: Any, values: dict[str, Any]
    ) -> None:
        """Set the columns, with the bookkeeping the type's own tools would do."""
        if applicability := getattr(row, "applicability", None):
            values = values | {
                "applicability": applicability
                | {k: v for k, v in values.items() if k in applicability}
            }
        columns = sa.inspect(record.model).columns
        if "updated_at" in columns:
            values = values | {"updated_at": datetime.now(UTC)}
        if "updated_by" in columns:
            values = values | {"updated_by": caller.get()}
        for name, value in values.items():
            setattr(row, name, value)
        row_id = row.id
        now = {c.name: getattr(row, k) for k, c in store.columns(record.model).items()}
        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            await explain(exc, record.model, row_id, now)
            raise

    async def _refuse_duplicate_check(
        self, session: AsyncSession, record: RecordType, id: Any, check: dict | None
    ) -> None:
        """Refuse a machine check that another approved rule already has."""
        # A judgment check has no fixed shape, so an identical one isn't a duplicate rule.
        if not check or check.get("kind") == "judgment":
            return
        flag = await find_conflicts(
            session,
            record.model,
            candidate_check=check,
            overlap_key_fields=(),
            candidate={},
            exclude_id=id,
        )
        if flag:
            raise RecordError("duplicate", fields=["check"], note=flag.note)

    async def current(self, record_type: str, id: RecordId) -> dict | None:
        """The live row in the form a version has, to compare them. None once deleted."""
        async with get_session_factory()() as session:
            return await versions.current(session, self.record_type(record_type), id)

    async def version_now(self, record_type: str, id: Any) -> int:
        async with get_session_factory()() as session:
            return await self.latest_version(session, record_type, id)

    async def latest_version(self, session: AsyncSession, record_type: str, id: Any) -> int:
        """The newest saved version of a record, or 0 when it has never changed."""
        newest = sa.select(sa.func.max(RecordHistory.id)).where(
            RecordHistory.record_type == record_type, RecordHistory.record_id == str(id)
        )
        return await session.scalar(newest) or 0

    @reported
    async def delete(self, record_type: str, id: RecordId) -> dict:
        async with get_session_factory()() as session:
            result = await self.write_delete(session, record_type, id)
            await session.commit()
        return result

    @reported
    async def preview_delete(self, record_type: str, id: RecordId) -> dict:
        """What ``delete`` would answer, without deleting."""
        async with get_session_factory()() as session:
            result = await self.write_delete(session, record_type, id)
            await session.rollback()
        return result

    async def write_delete(self, session: AsyncSession, record_type: str, id: RecordId) -> dict:
        """Take a record out of its table. History keeps it, with whatever goes along with it.
        The caller commits."""
        record = self.record_type(record_type)
        row = await self.resolve(session, record_type, id, lock=True)
        row_id = row.id
        used_by = await versions.blocking(session, self.records, row)
        if used_by:
            raise RecordError("in_use", used_by=used_by)
        try:
            await session.execute(sa.delete(record.model).where(record.model.id == row_id))
        except IntegrityError as exc:  # another caller added a reference since the count
            await session.rollback()
            await explain(exc, record.model, row_id, {})
            raise
        version = await self.latest_version(session, record_type, row_id)
        along = await versions.deleted_along(session, version)
        return {
            "deleted": True,
            "record_type": record_type,
            "id": plain_id(row_id),
            "version": version,
            **({"also_deleted": along} if along else {}),
        }

    @reported
    async def history(self, record_type: str, id: RecordId | None = None, limit: int = 50) -> dict:
        """Old versions of one record, newest first. Without an id, the deleted records."""
        record = self.record_type(record_type)
        limit = max(1, min(limit, MAX_FOUND))
        async with get_session_factory()() as session:
            if id is None:
                gone = await versions.deleted(session, record_type, record, limit)
                return {
                    "deleted": [
                        {"id": versions.id_of(record, e), "title": versions.title(record, e)}
                        | versions.describe(e)
                        for e in gone
                    ]
                }
            try:
                row_id = (await self.resolve(session, record_type, id)).id
            except RecordError:
                last = await versions.last_deleted(session, record_type, record, id)
                if last is None:
                    raise
                row_id = versions.id_of(record, last)
            entries = await versions.of_record(session, record_type, row_id, limit)
        return {
            "record_type": record_type,
            "id": plain_id(row_id),
            "versions": [
                versions.describe(e) | {"record": versions.readable(record, e.snapshot)}
                for e in entries
            ],
        }

    @reported
    async def restore(
        self,
        record_type: str,
        id: RecordId,
        version: int | None = None,
        *,
        allow_retired: bool = False,
    ) -> dict:
        """Bring back an old version of a live record, or a deleted record."""
        record = self.record_type(record_type)
        async with get_session_factory()() as session:
            try:
                row = await self.resolve(session, record_type, id, lock=True)
            except RecordError:
                last = await versions.last_deleted(session, record_type, record, id)
                if last is None:
                    raise
                result = await self._put_back(session, record_type, last, version, allow_retired)
            else:
                if version is None:
                    raise RecordError("version_required", hint="history lists the versions")
                result = await self._put_values(session, record_type, row, version, allow_retired)
            await session.commit()
        return result

    async def _put_values(
        self, session: AsyncSession, record_type: str, row: Any, version: int, allow_retired: bool
    ) -> dict:
        """Give a live record the editable values of an old version. Its status stays."""
        record = self.records[record_type]
        entry = await versions.named(session, record_type, row.id, version)
        old = await versions.values(session, record, entry.snapshot)
        old = {k: v for k, v in old.items() if k in record.editable or k in record.derived}
        changed = {k: old[k] for k in record.editable if k in old and getattr(row, k) != old[k]}
        result = {"record_type": record_type, "id": plain_id(row.id), "version": version}
        if not changed:
            return {"restored": False, **result}
        hits = await self._guard(record, changed, allow_retired)
        prepared = await record.prepare(session, row, changed) if record.prepare else {}
        await self._refuse_duplicate_check(session, record, row.id, changed.get("check"))
        await self._write(session, record, row, prepared | old)
        replaced = await self.latest_version(session, record_type, row.id)
        return {"restored": True, **result, "replaced_version": replaced, **hint_only(hits)}

    async def _put_back(
        self,
        session: AsyncSession,
        record_type: str,
        last: RecordHistory,
        version: int | None,
        allow_retired: bool,
    ) -> dict:
        """Insert a deleted record again, with the records that were deleted because of it."""
        record = self.records[record_type]
        row_id = versions.id_of(record, last)
        snapshot = last.snapshot
        if version is not None and version != last.id:
            entry = await versions.named(session, record_type, row_id, version)
            snapshot = versions.with_values_of(record, snapshot, entry.snapshot)
        along = await versions.along_with(session, self.records, record, last)
        rows = [(record, snapshot), *((self.records[e.record_type], e.snapshot) for e in along)]
        for kind, saved in rows:
            await self._guard(kind, versions.editable(kind, saved), allow_retired)
        await self._refuse_duplicate_check(session, record, row_id, snapshot.get("check"))
        for kind, saved in rows:
            typed = await versions.values(session, kind, saved)
            try:
                await versions.insert(session, kind, saved)
            except IntegrityError as exc:
                await session.rollback()
                now = {c.name: typed.get(k) for k, c in store.columns(kind.model).items()}
                await explain(exc, kind.model, typed["id"], now)
                raise
        counts = Counter(e.record_type for e in along)
        return {
            "restored": True,
            "record_type": record_type,
            "id": plain_id(row_id),
            "version": version or last.id,
            **({"also_restored": dict(counts)} if counts else {}),
        }
