"""Run a brain's own tools in this process, as the approver, with every write logged."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import FastMCPError
from fastmcp.tools.base import Tool

from src.core import record_store as store
from src.core.address_guard import fetch_address_book
from src.core.admin import audit
from src.core.changes import CHANGE, CHANGE_TYPE
from src.core.db import get_session_factory
from src.core.governance import acting_as_approver, coerce_record_id, require_approver
from src.core.history import ACTOR_ADMIN, acting_as
from src.core.record_service import RecordService
from src.core.records import RecordType, ToolTarget

DELETE_TOOL = "delete_permanently"

_CORE_TARGETS = {
    "approve": ToolTarget(None),
    "reject": ToolTarget(None, removes=True),
    "deprecate": ToolTarget(None, removes=True),
    DELETE_TOOL: ToolTarget(None, removes=True),
    "add": ToolTarget(None),
    "update": ToolTarget(None),
    "delete": ToolTarget(None, removes=True),
    "restore": ToolTarget(None),
}
# A tool is a write unless its name says it reads, so an unfamiliar name gets logged.
_READ_PREFIXES = ("get_", "list_", "search", "find", "history")
_READ_SUFFIXES = ("_status", "_stats")


@dataclass(frozen=True)
class Outcome:
    ok: bool
    data: dict[str, Any]


@dataclass(frozen=True)
class Affected:
    """The record a call writes. ``value`` is what the call names it by, or None for an add;
    ``row`` is the record as it stands, or None when there isn't one."""

    record_type: str | None = None
    value: str | None = None
    row: Any | None = None
    removes: bool = False


def is_write(name: str) -> bool:
    return not (name.startswith(_READ_PREFIXES) or name.endswith(_READ_SUFFIXES))


def _register_delete(mcp: FastMCP, records: dict[str, RecordType]) -> None:
    removable = {name: r.model for name, r in records.items() if r.delete == "permanent"}
    if not removable:
        return

    @mcp.tool(name=DELETE_TOOL)
    async def delete_permanently(record_type: str, id: int | str) -> dict:
        """Remove a record's row. The admin log keeps a copy of it, without the embedding.
        This tool exists only on the admin screen."""
        if not require_approver():
            return {"error": "not_authorized"}
        if record_type not in removable:
            return {"error": "unknown_record_type", "allowed": list(removable)}
        model = removable[record_type]
        try:
            key = coerce_record_id(model, id)
        except ValueError:
            return {"error": "invalid_id", "id": id}
        async with get_session_factory()() as session:
            row = await session.get(model, key)
            if row is None:
                return {"error": "not_found", "record_type": record_type, "id": id}
            await session.delete(row)
            await session.commit()
        return {"deleted": True, "record_type": record_type, "id": id}


class ToolRunner:
    """A brain's tools, plus the admin-only delete, on a FastMCP server nothing else can reach."""

    def __init__(self, brain: Any) -> None:
        self.records: dict[str, RecordType] = {
            **getattr(brain, "records", {}),
            CHANGE_TYPE: CHANGE,
        }
        self._targets = {**getattr(brain, "tool_targets", {}), **_CORE_TARGETS}
        self._mcp = FastMCP("brain-admin")
        brain.register(self._mcp)
        self.service = RecordService(getattr(brain, "records", {}), fetch_address_book)
        _register_delete(self._mcp, self.records)

    async def tools(self) -> list[Tool]:
        return sorted(await self._mcp.list_tools(), key=lambda t: t.name)

    async def get(self, name: str) -> Tool | None:
        return next((t for t in await self.tools() if t.name == name), None)

    def removes(self, name: str) -> bool:
        target = self._targets.get(name)
        return target is not None and target.removes

    async def affected(self, name: str, args: dict[str, Any]) -> Affected:
        target = self._targets.get(name)
        if target is None:
            return Affected()
        record_type = target.record_type or args.get("record_type")
        value = args.get(target.arg)
        if value is None:
            return Affected(record_type)
        record = self.records.get(record_type or "")
        row = await store.find(record, value, target.key) if record else None
        if record and row is None and target.record_type is None and record.key != "id":
            row = await store.find(record, record.stored_key(value), record.key)
        removes = target.removes
        if target.only_if:  # without a record to replace, the call is a plain add
            removes = removes and args.get(target.only_if) is True and row is not None
        return Affected(record_type, str(value), row, removes)

    async def run(self, name: str, args: dict[str, Any]) -> Outcome:
        if not is_write(name):
            return await self._call(name, args)
        hit = await self.affected(name, args)
        entry = await audit.begin(
            name,
            hit.record_type,
            str(hit.row.id) if hit.row else hit.value,
            args,
            store.as_dict(hit.row) if hit.row else None,
        )
        outcome = await self._call(name, args)
        await audit.finish(entry, outcome.ok, outcome.data)
        return outcome

    async def _call(self, name: str, args: dict[str, Any]) -> Outcome:
        try:
            with acting_as_approver(), acting_as(ACTOR_ADMIN):
                result = await self._mcp.call_tool(name, args)
        except FastMCPError as exc:
            return Outcome(False, {"error": str(exc)})
        data = result.structured_content or {}
        return Outcome(not result.is_error and "error" not in data, data)
