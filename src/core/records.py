"""What a brain holds and which tools change it.

Each brain declares ``records`` and ``tool_targets`` once. ``/api/proposed``, the governance
tools, and the admin screen all read those declarations, so a record type added to a brain
appears in each of them with no further code.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from src.core.governance import GovernanceMixin


@dataclass(frozen=True)
class RecordType:
    model: type
    title: Callable[[Any], str]
    summary: Callable[[Any], str | None]
    # "deprecate" keeps the row and hides it from agents. "permanent" removes the row, for a
    # brain whose reads ignore status. None: the admin screen offers no delete.
    delete: Literal["deprecate", "permanent"] | None = None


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
