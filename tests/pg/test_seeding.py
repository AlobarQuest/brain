"""Starter records load once, whatever happens to them later."""

import importlib
import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastmcp import FastMCP

from src.core.db import get_session_factory
from src.core.history import RecordHistory
from tests.pg.samples import service, versions


async def seed(name: str, **options) -> None:
    await importlib.import_module(f"src.brains.{name}.seed").seed(**options)


async def execute(sql: str) -> None:
    async with get_session_factory()() as session:
        await session.execute(sa.text(sql))
        await session.commit()


async def texts(model: type, column: str) -> list[str]:
    async with get_session_factory()() as session:
        return sorted(await session.scalars(sa.select(getattr(model, column))))


async def test_retitled_starter_lesson_is_not_added_again(pg_brain):
    from src.brains.infra.models import Lesson

    brain = pg_brain("infra")
    await seed("infra")
    before = await texts(Lesson, "title")
    records = service(brain)
    (first, *_) = (await records.find("lesson"))["records"]
    await records.update("lesson", first["id"], {"title": "retitled"})
    await seed("infra")
    after = await texts(Lesson, "title")
    assert len(after) == len(before)
    assert "retitled" in after


@pytest.mark.parametrize(("name", "record_type"), [("infra", "rule"), ("infra", "version")])
async def test_deleted_and_purged_starter_record_stays_gone(pg_brain, name, record_type):
    brain = pg_brain(name)
    await seed(name)
    records = service(brain)
    (first, *_) = (await records.find(record_type))["records"]
    await records.delete(record_type, first["id"])
    await execute("DELETE FROM record_history")
    await seed(name)
    found = (await records.find(record_type, limit=100))["records"]
    assert first["title"] not in [r["title"] for r in found]


async def test_deleted_road_stays_gone(pg_brain):
    brain = pg_brain("code")
    await seed("code")
    from src.brains.code.models import Road, Rule

    used = await texts(Rule, "road_slug")
    slug = next(s for s in await texts(Road, "slug") if s not in used)
    assert (await service(brain).delete("road", slug))["deleted"] is True
    await seed("code")
    assert slug not in await texts(Road, "slug")


async def test_new_starter_record_still_loads(pg_brain, monkeypatch):
    from src.brains.infra.models import Lesson

    pg_brain("infra")
    await seed("infra")
    before = await texts(Lesson, "title")
    read = Path.read_text

    def with_one_more(self, *args, **kwargs) -> str:
        text = read(self, *args, **kwargs)
        if self.name != "data.json":
            return text
        data = json.loads(text)
        data["lessons"].append({**data["lessons"][0], "title": "a new starter lesson"})
        return json.dumps(data)

    monkeypatch.setattr(Path, "read_text", with_one_more)
    await seed("infra")
    assert set(await texts(Lesson, "title")) - set(before) == {"a new starter lesson"}


@pytest.mark.parametrize("name", ["infra", "code"])
async def test_first_start_on_a_populated_database_changes_no_record(pg_brain, name):
    from src.brains.code.models import Road
    from src.brains.infra.models import Rule

    pg_brain(name)
    await seed(name)
    model, column = (Rule, "rule") if name == "infra" else (Road, "slug")
    before = await texts(model, column)
    await execute("DELETE FROM seeded")  # as it is right after the migration
    await seed(name)
    assert await texts(model, column) == before
    assert await versions() == []


async def test_force_still_overwrites(pg_brain):
    brain = pg_brain("infra")
    await seed("infra")
    records = service(brain)
    (first, *_) = (await records.find("version"))["records"]
    await records.update("version", first["id"], {"reason": "mine"})
    await seed("infra", skip_existing=False)
    (now,) = (await records.find("version", first["package"], limit=1))["records"]
    assert now["summary"] != "mine"
    async with get_session_factory()() as session:
        kept = await session.scalars(sa.select(RecordHistory.snapshot["reason"].astext))
        assert "mine" in list(kept)


@pytest.mark.parametrize(
    ("name", "types"), [("infra", ("rule", "lesson", "combo")), ("code", ("rule",))]
)
async def test_starter_records_land_approved(pg_brain, name, types):
    brain = pg_brain(name)
    await seed(name)
    async with get_session_factory()() as session:
        for record_type in types:
            rows = list(await session.scalars(sa.select(brain.records[record_type].model)))
            assert rows
            for row in rows:
                assert (row.status, row.authority) == ("approved", "informational")
                assert (row.proposed_by, row.reviewed_by) == ("seed", "seed")
                assert row.reviewed_at is not None


async def test_starter_rules_show_in_a_normal_read(pg_brain):
    mcp = FastMCP("t")
    pg_brain("code").register(mcp)
    await seed("code")
    read = (await mcp.call_tool("get_rules", {"road_slug": "meta-discipline"})).structured_content
    assert len(read["rules"]) == 2


async def test_starter_rule_waits_for_its_road(pg_brain):
    from src.brains.code.models import Road, Rule

    pg_brain("code")
    await seed("code")
    slug = (await texts(Rule, "road_slug"))[0]
    kept = [s for s in await texts(Rule, "road_slug") if s != slug]
    await execute(f"DELETE FROM rules WHERE road_slug = '{slug}'")
    await execute(f"DELETE FROM roads WHERE slug = '{slug}'")
    await execute("DELETE FROM seeded WHERE record_type = 'rule'")
    await seed("code")
    assert slug not in await texts(Road, "slug")
    assert await texts(Rule, "road_slug") == kept
    await execute(f"DELETE FROM seeded WHERE key = '{slug}'")
    await seed("code")
    assert slug in await texts(Rule, "road_slug")
