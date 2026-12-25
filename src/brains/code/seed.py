"""
Seed Code Brain with the road catalog + discipline rules from seed/data.json.

Roads are inserted before rules (rules FK road_slug -> roads.slug). Both are
race-safe idempotent upserts (ON CONFLICT DO NOTHING), so re-running is harmless
and only inserts rows that don't already exist.

Usage:
    python -m src.brains.code.seed                 # default (what start.sh runs)
    python -m src.brains.code.seed --skip-existing
    python -m src.brains.code.seed --force

`--skip-existing` and `--force` are accepted for parity with the other brains and
start.sh, but seeding is ALWAYS an idempotent ON CONFLICT DO NOTHING upsert, so
the two modes behave identically — there is no destructive overwrite path.
"""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from src.brains.code.models import Road
from src.brains.code.repositories.roads import RoadRepository
from src.brains.code.repositories.rules import RuleRepository
from src.core.db import get_session_factory
from src.core.governance import AUTHORITY_INFORMATIONAL, STATUS_APPROVED
from src.core.seeding import take_unseeded


def _seed_governance() -> dict:
    """Governance stamp for seeded rules/lessons/exemplars (curated data — lands
    approved/informational, not the server-default proposed, so it's visible on a
    fresh DB via the default read path). Roads are NOT governed (no GovernanceMixin)
    and must never receive these fields."""
    return {
        "status": STATUS_APPROVED,
        "authority": AUTHORITY_INFORMATIONAL,
        "proposed_by": "seed",
        "reviewed_by": "seed",
        "reviewed_at": datetime.now(UTC),
    }


async def seed(force: bool = False) -> None:
    data = json.loads((Path(__file__).parent / "seed" / "data.json").read_text())
    roads = data.get("roads", [])
    rules = data.get("rules", [])

    async with get_session_factory()() as session:
        roads_repo = RoadRepository(session)
        rules_repo = RuleRepository(session)

        roads = await take_unseeded(session, "road", roads, "slug", force=force)
        # Roads first — rules reference roads.slug. Roads are ungoverned; no stamp.
        roads_inserted = sum([await roads_repo.add_if_not_exists(r) for r in roads])
        # A rule whose road was deleted waits, unlisted, in case the road comes back.
        known = set(await session.scalars(sa.select(Road.slug)))
        rules = [r for r in rules if r["road_slug"] in known]
        rules = await take_unseeded(session, "rule", rules, "rule", force=force)
        # Rules are governed — curated seed data lands approved/informational.
        rules_inserted = sum(
            [await rules_repo.add_if_not_exists({**r, **_seed_governance()}) for r in rules]
        )
        await session.commit()

    print(
        f"Seed complete — roads: {roads_inserted} inserted / {len(roads)} new, "
        f"rules: {rules_inserted} inserted / {len(rules)} new"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed Code Brain database (idempotent upsert)")
    parser.add_argument("--skip-existing", action="store_true", default=True)
    parser.add_argument("--force", action="store_true")
    asyncio.run(seed(force=parser.parse_args().force))


if __name__ == "__main__":
    main()
