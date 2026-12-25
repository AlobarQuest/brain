"""Approver-only listing of proposed governed records (GET /api/proposed).

The auth middleware admits both the approver and contributor keys, so the route
re-checks the presented key against the approver key. ``require_approver`` reads
the FastMCP request context, which a plain REST route does not have, so the
comparison is made on the FastAPI request but through the same ``approver_ok``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from sqlalchemy import select
from starlette.responses import JSONResponse

from src.core.changes import CHANGE, CHANGE_TYPE, PendingChange
from src.core.config import get_settings
from src.core.db import get_session_factory
from src.core.governance import STATUS_PROPOSED, approver_ok
from src.core.records import RecordType, governed_models

SUMMARY_MAX = 500
CUT_NOTE = "This summary is cut short. Review the change on the admin screen."

# (model class, row -> the record's fields other than record_type)
ProposedSource = tuple[type, Callable[[Any], dict]]


def proposed_fields(row: Any, title: str, summary: str | None) -> dict:
    """The ProposedRecord fields common to every brain, for a brain's serializer."""
    return {
        "id": row.id if isinstance(row.id, int) else str(row.id),
        "title": title,
        "summary": (summary or "")[:SUMMARY_MAX],
        "proposed_by": row.proposed_by,
        "conflict_kind": row.conflict_kind,
        "conflict_note": row.conflict_note,
    }


def proposed_sources(records: dict[str, RecordType]) -> dict[str, ProposedSource]:
    """The governed record types of a brain, as sources for ``register_proposed_route``."""

    def source(record: RecordType) -> ProposedSource:
        return record.model, lambda row: proposed_fields(
            row, record.title(row), record.summary(row)
        )

    governed = {name: source(records[name]) for name in governed_models(records)}
    return governed | {CHANGE_TYPE: (PendingChange, _change_fields)}


def _change_fields(change: PendingChange) -> dict:
    summary = CHANGE.summary(change) or ""
    if len(summary) > SUMMARY_MAX:
        summary = f"{CUT_NOTE}\n\n{summary}"
    return proposed_fields(change, CHANGE.title(change), summary)


def register_proposed_route(app: FastAPI, sources: dict[str, ProposedSource]) -> None:
    """Register GET /api/proposed. Records are grouped by record_type in the
    order of ``sources``, id descending within each type."""

    @app.get("/api/proposed")
    async def list_proposed(request: Request):
        presented = request.headers.get("x-brain-key") or request.query_params.get("key")
        if not approver_ok(presented, get_settings().main_keys()):
            return JSONResponse({"error": "not_authorized"}, status_code=403)
        records: list[dict] = []
        async with get_session_factory()() as session:
            for record_type, (model, to_record) in sources.items():
                result = await session.execute(
                    select(model).where(model.status == STATUS_PROPOSED).order_by(model.id.desc())
                )
                records.extend(
                    {"record_type": record_type, **to_record(row)} for row in result.scalars()
                )
        return {"records": records}
