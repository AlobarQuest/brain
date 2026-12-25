"""Erase removes every copy of a record's text from the database."""

import asyncio

import sqlalchemy as sa

from src.brains.app.tools import knowledge
from src.core import record_store as store
from src.core.admin import audit
from src.core.admin.tools import ToolRunner
from src.core.changes import Changes
from src.core.db import get_session_factory
from src.core.erase import erase
from src.core.history import purge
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


async def test_erase_finds_a_text_whose_spacing_changed(pg_brain):
    """Onboarding cuts a document into chunks, and rebuilds the space between paragraphs."""
    runner = ToolRunner(pg_brain("app"))
    readme = f"First paragraph.\n\n\nSecond one,\n{SECRET}, and its end."
    await runner.run("onboard_app", {"slug": "x", "name": "X", "readme": readme})
    await asyncio.gather(*knowledge._background_tasks)
    (chunk,) = (await runner.service.find("app_knowledge", SECRET))["records"]
    assert set(await tables_holding(SECRET)) == {"app_knowledge", "admin_log"}
    await runner.run("erase", {"record_type": "app_knowledge", "id": chunk["id"]})
    assert await tables_holding(SECRET) == []


async def purge_all() -> None:
    async with get_session_factory()() as session:
        await purge(session, -1)
        await session.commit()


async def test_erase_after_the_versions_are_purged(pg_brain):
    runner = ToolRunner(pg_brain("open"))
    await runner.run("capture_thought", {"content": SECRET})
    ((thought),) = (await runner.service.find("thought"))["records"]
    named = {"record_type": "thought", "id": thought["id"]}
    await runner.run("update", {**named, "fields": {"content": "redacted"}})
    await purge_all()
    assert (await runner.run("erase", named)).ok
    assert await tables_holding(SECRET) == []


async def test_erase_a_record_deleted_long_ago(pg_brain):
    runner = ToolRunner(pg_brain("open"))
    await runner.run("capture_thought", {"content": SECRET})
    ((thought),) = (await runner.service.find("thought"))["records"]
    named = {"record_type": "thought", "id": thought["id"]}
    await runner.run("delete", named)
    await purge_all()
    assert await tables_holding(SECRET) == ["admin_log"]
    assert (await runner.affected("erase", named)).before is not None
    assert (await runner.run("erase", named)).ok
    assert await tables_holding(SECRET) == []
    assert (await runner.affected("erase", named)).before is None
    assert (await runner.run("erase", named)).data["error"] == "not_found"


async def test_erase_a_short_text_leaves_other_entries_alone(pg_brain):
    runner = ToolRunner(pg_brain("infra"))
    lesson = {"title": "test", "content": "c", "severity": "INFO"}
    added = await runner.run("add_lesson", lesson)
    failed = {"content": "x", "severity": "NOPE"}
    await runner.run("add_lesson", {**failed, "title": "the latest test"})
    await runner.run("add_lesson", {**failed, "title": "other", "severity": "INFO", "app": 5})
    await runner.run("add_lesson", {**failed, "title": "test"})
    await runner.run("erase", {"record_type": "lesson", "id": added.data["id"]})
    rows, _ = await store.list_records(audit.RECORD)
    assert [r.arguments.get("title") for r in reversed(rows)] == [
        None,
        "the latest test",
        "other",
        None,
        None,
    ]
