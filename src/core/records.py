"""What a brain holds and which tools change it.

Each brain declares ``records`` and ``tool_targets`` once. ``/api/proposed``, the governance
tools, and the admin screen all read those declarations, so a record type added to a brain
appears in each of them with no further code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.governance import GovernanceMixin

# Builds values that need the network, such as an embedding, from the changed fields. Runs
# before the transaction, so no connection is held while it waits.
Enrich = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# Checks a type's own rules inside the transaction, and returns every column to set. It gets
# the locked row as it stands and the changed fields, and raises RecordError to refuse.
Prepare = Callable[[AsyncSession, Any, dict[str, Any]], Awaitable[dict[str, Any]]]


class RecordError(Exception):
    """A write that is refused. ``payload`` is what the caller gets back."""

    def __init__(self, error: str, **details: Any) -> None:
        super().__init__(error)
        self.payload = {"error": error, **details}


@dataclass(frozen=True)
class RecordType:
    model: type
    title: Callable[[Any], str]
    summary: Callable[[Any], str | None]
    # "deprecate" keeps the row and hides it from agents. "permanent" removes the row, for a
    # brain whose reads ignore status. None: the admin screen offers no delete.
    delete: Literal["deprecate", "permanent"] | None = None
    key: str = "id"  # the column people know the record by; a call may use it as the id
    editable: tuple[str, ...] = ()  # what an update can set, by attribute name
    derived: tuple[str, ...] = ()  # what enrich and prepare fill in from the editable ones
    enrich: Enrich | None = None
    prepare: Prepare | None = None
    guard_addresses: bool = True  # refuse a retired host address in an update


@dataclass(frozen=True)
class ToolTarget:
    """Which record a tool writes. An existing one is found by matching argument ``arg`` to
    column ``key``; when the call has no such argument, the tool is adding a record."""

    record_type: str | None  # None: the tool's own record_type argument names it
    arg: str = "id"
    key: str = "id"
    removes: bool = False  # it can take an existing record out of use
    only_if: str | None = None  # it removes only when this argument is true


def governed_models(records: dict[str, RecordType]) -> dict[str, type]:
    return {name: r.model for name, r in records.items() if issubclass(r.model, GovernanceMixin)}
