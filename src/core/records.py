"""What a brain holds and which tools change it.

Each brain declares ``records`` and ``tool_targets`` once. ``/api/proposed``, the governance
tools, and the admin screen all read those declarations, so a record type added to a brain
appears in each of them with no further code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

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


@dataclass(frozen=True, eq=False)  # compared by identity, because names is a dict
class Add:
    """How a type gains a record: its brain's own add tool, or a function when it has none."""

    tool: str = ""
    key: str = ""  # the input that holds the record's key, when it isn't named like the column
    names: Mapping[str, str] = field(default_factory=dict)  # field name to the tool's own name
    hidden: tuple[str, ...] = ()  # tool inputs that would change another record
    run: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None


@dataclass(frozen=True)
class RecordType:
    model: type
    title: Callable[[Any], str]
    summary: Callable[[Any], str | None]
    key: str = "id"  # the column people know the record by; a call may use it as the id
    key_form: Callable[[str], str | None] | None = None  # how a caller's key is stored
    add: Add | None = None
    editable: tuple[str, ...] = ()  # what an update can set, by attribute name
    derived: tuple[str, ...] = ()  # what enrich and prepare fill in from the editable ones
    enrich: Enrich | None = None
    prepare: Prepare | None = None
    guard_addresses: bool = True  # refuse a retired host address in an update
    reviewed: bool = True  # False: a record lands approved, and no one approves or rejects it

    def stored_key(self, value: Any) -> str:
        """A natural key from a caller, as the ``key`` column holds it."""
        return (self.key_form and self.key_form(str(value))) or str(value)


@dataclass(frozen=True)
class ToolTarget:
    """Which record a tool writes. An existing one is found by matching argument ``arg`` to
    column ``key``; when the call has no such argument, the tool is adding a record."""

    record_type: str | None  # None: the tool's own record_type argument names it
    arg: str = "id"
    key: str = "id"
    removes: bool = False  # it can take an existing record out of use
    only_if: str | None = None  # it removes only when this argument is true
    # For a tool that doesn't return the id of the record it added: the argument that the record
    # holds as it was passed, in the column of the same name.
    saved_as: str | None = None


def governed_models(records: dict[str, RecordType]) -> dict[str, type]:
    """The types that approve and reject decide."""
    return {
        name: r.model
        for name, r in records.items()
        if r.reviewed and issubclass(r.model, GovernanceMixin)
    }
