"""The database keeps the old version of every record, whichever code path writes it."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import sqlalchemy as sa

from src.core.db import get_session_factory
from src.core.history import RecordHistory, purge
from tests.pg.conftest import BRAINS


async def entries() -> list[RecordHistory]:
    async with get_session_factory()() as session:
        rows = await session.scalars(sa.select(RecordHistory).order_by(RecordHistory.id))
        return list(rows)


async def save(*rows):
    async with get_session_factory()() as session:
        session.add_all(rows)
        await session.commit()
    return rows


async def an_app_with_a_chunk():
    from src.brains.app.models import App, AppKnowledge

    (app,) = await save(App(slug="one", name="One"))
    (chunk,) = await save(
        AppKnowledge(
            app_id=app.id,
            app_slug="one",
            knowledge_type="architecture",
            content="text",
            content_hash="h",
            status="approved",
        )
    )
    return app, chunk


@pytest.mark.parametrize("name", BRAINS)
async def test_every_record_type_is_tracked(pg_brain, name):
    brain = pg_brain(name)
    async with get_session_factory()() as session:
        found = await session.execute(
            sa.text(
                "SELECT tgrelid::regclass::text, encode(tgargs, 'escape') FROM pg_trigger "
                "WHERE tgname = 'keep_version'"
            )
        )
        tracked = {(table, args.split("\\000")[0]) for table, args in found}
    assert tracked == {(r.model.__tablename__, t) for t, r in brain.records.items()}


async def test_bulk_update_is_saved(pg_brain):
    from src.brains.app.repositories.knowledge import KnowledgeRepository

    pg_brain("app")
    _, chunk = await an_app_with_a_chunk()
    async with get_session_factory()() as session:
        assert await KnowledgeRepository(session).deactivate(chunk.id)
        await session.commit()
    (entry,) = await entries()
    assert (entry.record_type, entry.record_id, entry.op) == (
        "app_knowledge",
        str(chunk.id),
        "UPDATE",
    )
    assert (entry.snapshot["is_active"], entry.snapshot["status"]) == (True, "approved")


async def test_bookkeeping_only_update_saves_nothing(pg_brain):
    from src.brains.app.repositories.apps import AppRepository

    pg_brain("app")
    await an_app_with_a_chunk()
    async with get_session_factory()() as session:
        await AppRepository(session).mark_onboarding_status(
            "one", "complete", onboarded_at=datetime.now(UTC)
        )
        await session.commit()
    assert await entries() == []


async def test_rolled_back_write_saves_nothing(pg_brain):
    from src.brains.app.repositories.apps import AppRepository

    pg_brain("app")
    await an_app_with_a_chunk()
    async with get_session_factory()() as session:
        await AppRepository(session).update_app("one", name="Two")
        await session.rollback()
    assert await entries() == []


async def test_actor_comes_from_the_key(pg_brain):
    from src.brains.infra.models import Rule
    from src.core.admin.tools import ToolRunner
    from src.core.app import create_app

    brain = pg_brain("infra")
    (rule,) = await save(Rule(severity="WARN", category="c", rule="r", reason="0"))
    app = create_app()

    async def update_over_http(key: str, reason: str) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://brain"
        ) as client:
            response = await client.post(
                "/mcp/",
                headers={"x-brain-key": key, "accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "update_rule",
                        "arguments": {"id": rule.id, "reason": reason},
                    },
                },
            )
            assert response.json()["result"]["isError"] is False

    async with app.router.lifespan_context(app):
        await update_over_http("a" * 64, "1")
        await update_over_http("c" * 64, "2")
    outcome = await ToolRunner(brain).run("update_rule", {"id": rule.id, "reason": "3"})
    assert outcome.ok
    async with get_session_factory()() as session:
        (await session.get_one(Rule, rule.id)).reason = "4"
        await session.commit()
    assert [(e.actor, e.snapshot["reason"]) for e in await entries()] == [
        ("approver key", "0"),
        ("contributor key", "1"),
        ("admin screen", "2"),
        ("system", "3"),
    ]


async def test_purge_keeps_newer_entries(pg_brain):
    pg_brain("infra")
    now = datetime.now(UTC)
    await save(
        *(
            RecordHistory(
                record_type="rule",
                record_id=str(days),
                op="DELETE",
                tx=1,
                snapshot={},
                at=now - timedelta(days=days),
            )
            for days in (91, 89)
        )
    )
    async with get_session_factory()() as session:
        assert await purge(session, 90) == 1
        await session.commit()
    assert [e.record_id for e in await entries()] == ["89"]


@pytest.mark.parametrize("name", BRAINS)
async def test_migration_goes_down_and_up(pg_server, pg_brain, name):
    import os

    from tests.pg.conftest import alembic

    pg_brain(name)
    env = {k: os.environ[k] for k in os.environ if k.startswith("POSTGRES_")}
    env |= {"BRAIN_TYPE": name, "MCP_ACCESS_KEY": "a" * 64}
    alembic(env, "downgrade", "-1")
    alembic(env, "upgrade", "head")


async def test_app_migration_corrects_hidden_chunks_left_active(pg_server, pg_brain):
    import os

    from src.brains.app.models import AppKnowledge
    from tests.pg.conftest import alembic

    pg_brain("app")
    _, chunk = await an_app_with_a_chunk()
    env = {k: os.environ[k] for k in os.environ if k.startswith("POSTGRES_")}
    env |= {"BRAIN_TYPE": "app", "MCP_ACCESS_KEY": "a" * 64}
    alembic(env, "downgrade", "-1")
    async with get_session_factory()() as session:
        await session.execute(sa.text("UPDATE app_knowledge SET status = 'deprecated'"))
        await session.commit()
    alembic(env, "upgrade", "head")
    async with get_session_factory()() as session:
        assert (await session.get_one(AppKnowledge, chunk.id)).is_active is False
    assert await entries() == []
