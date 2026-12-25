"""Erase removes every copy of a record's text from the database."""

import sqlalchemy as sa

from src.core.admin.tools import ToolRunner
from src.core.changes import Changes
from src.core.db import get_session_factory
from src.core.erase import erase
from tests.pg import samples
from tests.pg.samples import SAMPLES, service

SECRET = "the private sentence that nobody was meant to save here"


async def tables_holding(text: str) -> list[str]:
    async with get_session_factory()() as session:
        names = await session.scalars(
            sa.text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        found = []
        for name in names:
            query = sa.text(f'SELECT count(*) FROM "{name}" t WHERE strpos(t::text, :text) > 0')
            if await session.scalar(query, {"text": text}):
                found.append(name)
        return found


async def test_erase_leaves_no_copy(pg_brain):
    brain = pg_brain("infra")
    runner = ToolRunner(brain)
    fields = {"title": "t", "content": SECRET}
    added = await runner.run("add", {"record_type": "lesson", "fields": fields})
    id = added.data["id"]
    await runner.run("add_lesson", {"title": "other", "content": f"quotes {SECRET}"})
    await runner.run("update", {"record_type": "lesson", "id": id, "fields": {"content": "x"}})
    await Changes(runner.service).propose_update("lesson", id, {"content": f"again {SECRET}"})
    assert set(await tables_holding(SECRET)) == {
        "lessons",
        "admin_log",
        "record_history",
        "pending_changes",
    }
    result = await erase(runner.service, "lesson", id)
    assert result == {"erased": True, "record_type": "lesson", "id": id, "records": 1}
    assert await tables_holding(SECRET) == ["lessons"]  # the other lesson that quotes it


async def test_erase_an_app_takes_its_knowledge(pg_brain):
    brain = pg_brain("app")
    chunk = await samples.chunk(SECRET)
    records = service(brain)
    await records.update("app_knowledge", str(chunk.id), {"content": "clean"})
    await records.delete("app_knowledge", str(chunk.id))
    result = await erase(records, "app", "app-a")
    assert (result["erased"], result["records"]) == (True, 2)
    assert await tables_holding(SECRET) == []


async def test_erase_a_deleted_record(pg_brain):
    brain = pg_brain("open")
    row = await samples.thought(SECRET)
    records = service(brain)
    await records.delete("thought", str(row.id))
    assert (await erase(records, "thought", str(row.id)))["erased"] is True
    assert await tables_holding(SECRET) == []
    assert (await erase(records, "thought", str(row.id)))["error"] == "not_found"


async def test_erase_refuses_a_road_in_use_and_changes_nothing(pg_brain):
    brain = pg_brain("code")
    await SAMPLES["code", "rule"].make()
    records = service(brain)
    assert (await erase(records, "road", "road-a"))["error"] == "in_use"
    assert len((await records.find("road"))["records"]) == 1
