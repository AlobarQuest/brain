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
from src.core.erase import erase, has_traces
from src.core.governance import acting_as_approver
from src.core.history import ACTOR_ADMIN, acting_as
from src.core.record_service import RecordService
from src.core.records import RecordType, ToolTarget

ERASE_TOOL = "erase"

_CORE_TARGETS = {
    "approve": ToolTarget(None),
    "reject": ToolTarget(None, removes=True),
    "deprecate": ToolTarget(None, removes=True),
    ERASE_TOOL: ToolTarget(None, removes=True),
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
    ``before`` is the record as it stands, or None when there isn't one."""

    record_type: str | None = None
    value: str | None = None
    record_id: str | None = None
    before: dict[str, Any] | None = None
    removes: bool = False


def is_write(name: str) -> bool:
    return not (name.startswith(_READ_PREFIXES) or name.endswith(_READ_SUFFIXES))


def _register_erase(mcp: FastMCP, service: RecordService) -> None:
    @mcp.tool(name=ERASE_TOOL)
    async def erase_for_good(record_type: str, id: int | str) -> dict:
        """Remove a record, its old versions, its proposed changes, and its text in the admin
        log. For a secret or private text saved by mistake. It can't be undone. It also removes
        whatever a delete takes along, such as an app's knowledge. Database backups keep their
        copies until they expire. This tool exists only on the admin screen."""
        return await erase(service, record_type, id)


class ToolRunner:
    """A brain's tools, plus the admin-only erase, on a FastMCP server nothing else can reach."""

    def __init__(self, brain: Any) -> None:
        self.records: dict[str, RecordType] = {
            **getattr(brain, "records", {}),
            CHANGE_TYPE: CHANGE,
        }
        self._targets = {**getattr(brain, "tool_targets", {}), **_CORE_TARGETS}
        self._mcp = FastMCP("brain-admin")
        brain.register(self._mcp)
        self.service = RecordService(getattr(brain, "records", {}), fetch_address_book)
        _register_erase(self._mcp, self.service)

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
        if row is not None:
            return Affected(record_type, str(value), str(row.id), store.as_dict(row), removes)
        if name == ERASE_TOOL and record_type in self.service.records:
            gone = await self._deleted(record_type, value)
            if gone is not None:
                return Affected(record_type, str(value), *gone, removes)
            if await has_traces(record_type, value):
                note = (
                    "Deleted, and past the time its versions are kept. Only log entries are left."
                )
                return Affected(record_type, str(value), str(value), {"record": note}, removes)
        return Affected(record_type, str(value), None, None, removes)

    async def _deleted(self, record_type: str, value: Any) -> tuple[str, dict[str, Any]] | None:
        """The id and last content of a deleted record, which can still be erased."""
        found = await self.service.history(record_type, value, limit=1)
        if "error" in found:
            return None
        return str(found["id"]), found["versions"][0]["record"]

    async def run(self, name: str, args: dict[str, Any]) -> Outcome:
        if not is_write(name):
            return await self._call(name, args)
        hit = await self.affected(name, args)
        entry = await audit.begin(
            name,
            hit.record_type,
            hit.record_id or hit.value,
            args,
            hit.before,
        )
        outcome = await self._call(name, args)
        await audit.finish(entry, outcome.ok, outcome.data, await self._added(name, args, outcome))
        return outcome

    async def _added(self, name: str, args: dict[str, Any], outcome: Outcome) -> Any | None:
        """The id of the record this call added, when its tool doesn't return one."""
        target = self._targets.get(name)
        if not outcome.ok or target is None or target.saved_as is None:
            return None
        model = self.records[target.record_type or ""].model
        return await store.newest_id(model, target.saved_as, args[target.saved_as])

    async def _call(self, name: str, args: dict[str, Any]) -> Outcome:
        try:
            with acting_as_approver(), acting_as(ACTOR_ADMIN):
                result = await self._mcp.call_tool(name, args)
        except FastMCPError as exc:
            return Outcome(False, {"error": str(exc)})
        data = result.structured_content or {}
        return Outcome(not result.is_error and "error" not in data, data)
