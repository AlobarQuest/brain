import json
from typing import Any

from fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field

from src.brains.infra.models import Combo
from src.brains.infra.repositories.combos import ComboRepository
from src.brains.infra.repositories.environments import EnvironmentRepository
from src.core.address_guard import guard_fields, hold_for_retired, scan
from src.core.db import get_session_factory
from src.core.governance import STATUS_APPROVED, proposed_defaults


class NewCombo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    packages: dict[str, Any]
    ecosystem: str = Field(min_length=1)
    flavor: str | None = None
    confirmed_in: list[str] = []
    proposed_by: str | None = None
    auto_approve: bool | None = None


async def add_combo(fields: dict) -> dict:
    """Insert a combo, approved or proposed by the same rules as a lesson."""
    new = NewCombo.model_validate(fields)
    data = new.model_dump(exclude={"proposed_by", "auto_approve"})
    data |= proposed_defaults(
        proposed_by=new.proposed_by,
        applicability={"name": new.name, "ecosystem": new.ecosystem},
        auto_approve=new.auto_approve,
    )
    async with get_session_factory()() as session:
        hits = scan(
            [new.name, new.description, json.dumps(new.packages)],
            await EnvironmentRepository(session).address_book(),
        )
        hold_for_retired(data, hits)
        combo = Combo(**data)
        session.add(combo)
        await session.commit()
        return {
            "created": True,
            "id": combo.id,
            "name": combo.name,
            "status": combo.status,
            **guard_fields(hits, held=True),
        }


def register_combo_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def get_combo(name: str) -> dict:
        """Get the full validated package set for a named stack combo. Use this to look up pre-approved dependency sets for a given deployment flavor."""
        async with get_session_factory()() as session:
            repo = ComboRepository(session)
            c = await repo.get_by_name(name)
            # Not in the repository: the seed uses get_by_name to find a row of any status.
            if c is None or c.status != STATUS_APPROVED:
                return {"error": "not_found", "name": name}
            return {
                "name": c.name,
                "description": c.description,
                "ecosystem": c.ecosystem,
                "flavor": c.flavor,
                "packages": c.packages,
                "confirmed_in": c.confirmed_in or [],
            }

    @mcp.tool()
    async def list_combos(
        ecosystem: str | None = None,
        flavor: str | None = None,
        limit: int = 100,
        include_proposed: bool = False,
        min_authority: str | None = None,
    ) -> dict:
        """List all stack combos, optionally filtered by ecosystem or deployment flavor. Returns
        pre-validated dependency sets. Non-approved (proposed/deprecated/superseded) combos are
        excluded unless include_proposed is set. min_authority filters to authority >= the given
        rank (informational < recommended < required)."""
        limit = max(1, min(limit, 100))
        async with get_session_factory()() as session:
            repo = ComboRepository(session)
            combos = await repo.list_all(
                ecosystem=ecosystem,
                flavor=flavor,
                limit=limit,
                include_proposed=include_proposed,
                min_authority=min_authority,
            )
            results = [
                {
                    "name": c.name,
                    "description": c.description,
                    "ecosystem": c.ecosystem,
                    "flavor": c.flavor,
                    "packages": c.packages,
                    "confirmed_in": c.confirmed_in or [],
                    "status": c.status,
                    "authority": c.authority,
                    "applicability": c.applicability,
                    "conflict": c.conflict_kind,
                }
                for c in combos
            ]
            return {"combos": results}
