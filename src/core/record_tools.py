"""The six tools that every brain has, for every record type it holds."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from src.core.address_guard import fetch_address_book
from src.core.changes import Changes
from src.core.db import get_session_factory
from src.core.governance import register_governance_tools, require_approver
from src.core.record_service import (
    AddressBookSource,
    RecordService,
    explain,
    plain_id,
    reported,
)
from src.core.records import RecordError, RecordType, governed_models


def _problems(exc: ValidationError) -> dict[str, str]:
    return {".".join(map(str, e["loc"])): e["msg"] for e in exc.errors()}


class Adder:
    """Adds a record through its brain's own add tool, so that tool's checks apply."""

    def __init__(self, mcp: FastMCP, service: RecordService) -> None:
        self._mcp = mcp
        self._service = service

    async def _existing(self, record_type: str, key: Any) -> Any | None:
        async with get_session_factory()() as session:
            try:
                return await self._service.resolve(session, record_type, str(key), by_key=True)
            except RecordError:
                return None

    @reported
    async def add(self, record_type: str, fields: dict[str, Any]) -> dict:
        record = self._service.record_type(record_type)
        if record.add is None:
            raise RecordError("cannot_add", record_type=record_type)
        key = fields.get(record.add.key or record.key) if record.key != "id" else None
        if key is not None and (row := await self._existing(record_type, key)):
            raise RecordError("duplicate", fields=[record.key], id=plain_id(row.id))
        try:
            result = await self._run(record, fields)
        except ToolError as exc:
            if isinstance(exc.__cause__, IntegrityError):
                await explain(exc.__cause__, record.model, None, fields)
            raise
        except IntegrityError as exc:
            await explain(exc, record.model, None, fields)
            raise
        if "error" in result or "id" in result or key is None:
            return result
        row = await self._existing(record_type, key)
        return result | ({"id": plain_id(row.id)} if row else {})

    async def _run(self, record: RecordType, fields: dict[str, Any]) -> dict[str, Any]:
        add = record.add
        assert add is not None
        if add.run is not None:
            try:
                return await add.run(fields)
            except ValidationError as exc:
                raise RecordError("invalid_fields", fields=_problems(exc)) from exc
        tool = await self._mcp.get_tool(add.tool)
        assert tool is not None
        ours = {theirs: name for name, theirs in add.names.items()}
        inputs = tool.parameters["properties"].keys() - set(add.hidden)
        accepts = {ours.get(name, name): name for name in inputs}
        required = {ours.get(name, name) for name in tool.parameters.get("required", [])}
        problems = {name: "unknown field" for name in fields if name not in accepts}
        problems |= {name: "required" for name in required if name not in fields}
        if not problems:
            args = {accepts[name]: value for name, value in fields.items()}
            try:
                return (await self._mcp.call_tool(add.tool, args)).structured_content or {}
            except ValidationError as exc:
                problems = _problems(exc)
        raise RecordError(
            "invalid_fields", fields=problems, accepts=sorted(accepts), required=sorted(required)
        )


def register_record_tools(
    mcp: FastMCP,
    records: dict[str, RecordType],
    *,
    address_book: AddressBookSource = fetch_address_book,
    deprecate: bool = True,
) -> RecordService:
    """Register the six tools, and approve, reject, and deprecate. Register the brain's own
    add tools too, because ``add`` calls them."""
    service = RecordService(records, address_book)
    changes = Changes(service)
    adder = Adder(mcp, service)
    governed = governed_models(records) if deprecate else {}
    register_governance_tools(mcp, governed, changes=changes, deprecate=deprecate)

    @mcp.tool()
    async def find(record_type: str, text: str = "", limit: int = 20) -> dict:
        """Find records of any type by their text, and get the ids that update, delete, history,
        and restore need. Use the brain's own search and get tools to answer a question; use this
        one to pick the record to change. It also returns proposed and deprecated records, each
        with its status, but not deleted ones. An unknown record_type returns the allowed ones."""
        return await service.find(record_type, text, limit)

    @mcp.tool()
    async def add(record_type: str, fields: dict[str, Any]) -> dict:
        """Add a record of any type. It runs the brain's own tool for that type, such as
        add_lesson, with the same checks, inputs, and approval rules. To change a record that
        exists, use update, not add. Fields that don't fit return an error that lists the
        accepted ones."""
        return await adder.add(record_type, fields)

    @mcp.tool()
    async def update(
        record_type: str, id: int | str, fields: dict[str, Any], allow_retired: bool = False
    ) -> dict:
        """Change fields of a record and keep its id. Name only the fields that change. Use this
        to correct or extend a record, instead of adding a replacement for it. id can also be the
        slug, package, role, or name. The old version stays in history for 90 days, and restore
        brings it back. With the approver key the change applies at once. With another key it
        waits for approval, and the record stays as it is until then. Text that names a retired
        host address is refused unless allow_retired is true."""
        if require_approver():
            return await service.update(record_type, id, fields, allow_retired=allow_retired)
        return await changes.propose_update(record_type, id, fields, allow_retired=allow_retired)

    @mcp.tool()
    async def delete(record_type: str, id: int | str) -> dict:
        """Delete a record that is wrong or no longer needed. No read or search returns it
        after that. restore brings it back for 90 days. Deleting an app also deletes its
        knowledge. A record that others refer to is refused, with a count of them. With the
        approver key the delete applies at once. With another key it waits for approval."""
        if require_approver():
            return await service.delete(record_type, id)
        return await changes.propose_delete(record_type, id)

    @mcp.tool()
    async def history(record_type: str, id: int | str | None = None, limit: int = 50) -> dict:
        """List the old versions of a record, newest first, each with its version number, when it
        was replaced, and by which key. Without an id, list the deleted records of that type.
        Versions are kept for 90 days."""
        return await service.history(record_type, id, limit)

    @mcp.tool()
    async def restore(
        record_type: str, id: int | str, version: int | None = None, allow_retired: bool = False
    ) -> dict:
        """Bring back a deleted record, or an old version of a record. APPROVER KEY ONLY. A
        deleted record needs no version. For an old version, pass its number from history. The
        record's status doesn't change, and restoring can itself be undone."""
        if not require_approver():
            return {"error": "not_authorized", "hint": "restore requires the approver key"}
        return await service.restore(record_type, id, version, allow_retired=allow_retired)

    return service
