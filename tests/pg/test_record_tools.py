"""The six tools over HTTP, for every record type, with each key."""

from contextlib import asynccontextmanager
from datetime import date

import httpx
import pytest
from fastmcp import FastMCP

from src.core.db import get_session_factory
from src.core.registry import load_brain
from tests.pg import samples
from tests.pg.conftest import BRAINS
from tests.pg.samples import EVERY_TYPE, SAMPLES, reload

APPROVER, CONTRIBUTOR = "a" * 64, "c" * 64
TOOLS = ("find", "add", "update", "delete", "history", "restore")

NEW = {
    ("infra", "rule"): {"severity": "WARN", "category": "c", "rule": "added", "reason": "r"},
    ("infra", "lesson"): {"title": "added", "content": "c"},
    ("infra", "combo"): {
        "name": "added",
        "description": "d",
        "packages": {"a": "1"},
        "ecosystem": "x",
    },
    ("infra", "version"): {
        "package": "added",
        "canonical": "1.0",
        "ecosystem": "x",
        "reason": "r",
    },
    ("infra", "environment"): {
        "role": "added",
        "description": "d",
        "provider": "p",
        "location": "l",
        "addresses": {"ipv4": "192.0.2.7"},
        "current_since": "2026-01-02",
    },
    ("code", "road"): {
        "slug": "added",
        "name": "added",
        "category": "api",
        "status": "paved",
        "summary": "s",
    },
    ("code", "rule"): {
        "road_slug": "road-a",
        "severity": "WARN",
        "category": "api",
        "rule": "added",
        "reason": "r",
    },
    ("code", "lesson"): {"title": "added", "content": "c"},
    ("code", "exemplar"): {"road_slug": "road-a", "label": "added", "location": "l"},
    ("app", "app"): {"slug": "added", "name": "added", "readme": "text"},
    ("app", "repository"): {
        "github_repo": "O/added",
        "default_branch_landing": "redeploys",
        "default_branch_landing_evidence": "read ci.yml",
    },
    ("app", "app_knowledge"): {
        "app_slug": "app-a",
        "knowledge_type": "architecture",
        "content": "added",
    },
    ("open", "thought"): {"content": "added"},
}


@asynccontextmanager
async def calling(key: str = APPROVER):
    from src.core.app import create_app

    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://brain") as http,
    ):

        async def call(tool: str, _key: str = key, **arguments) -> dict:
            response = await http.post(
                "/mcp/",
                headers={"x-brain-key": _key, "accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": arguments},
                },
            )
            result = response.json()["result"]
            assert result["isError"] is False, result
            return result["structuredContent"]

        call.http = http
        yield call


async def parents(name: str) -> None:
    if name == "code":
        await samples.road()
    if name == "app":
        await samples.app()


@pytest.fixture(autouse=True)
def no_onboarding_job(monkeypatch):
    from src.brains.app.tools import knowledge

    async def job(**_kwargs) -> None:
        pass

    monkeypatch.setattr(knowledge, "run_onboarding_job", job)


async def test_tools_are_identical_in_every_brain():
    from src.core.config import BrainType

    seen = []
    for name in BRAINS:
        mcp = FastMCP("t")
        load_brain(BrainType(name)).register(mcp)
        tools = {t.name: t for t in await mcp.list_tools()}
        seen.append([(tools[t].parameters, tools[t].description) for t in TOOLS])
    assert all(s == seen[0] for s in seen)


@EVERY_TYPE
async def test_round_trip_over_http(pg_brain, name, record_type):
    pg_brain(name)
    await parents(name)
    new, change = NEW[name, record_type], SAMPLES[name, record_type].fields
    async with calling() as call:
        added = await call("add", record_type=record_type, fields=new)
        assert "error" not in added, added
        id = added["id"]
        found = await call("find", record_type=record_type, text="added")
        assert [r["id"] for r in found["records"]] == [id]
        updated = await call("update", record_type=record_type, id=id, fields=change)
        assert updated["updated"] is True, updated
        listed = await call("history", record_type=record_type, id=id)
        assert [v["by"] for v in listed["versions"]] == ["approver key"]
        assert (await call("delete", record_type=record_type, id=id))["deleted"] is True
        gone = await call("history", record_type=record_type)
        assert [r["id"] for r in gone["deleted"]] == [id]
        assert (await call("restore", record_type=record_type, id=id))["restored"] is True


@EVERY_TYPE
async def test_add_refuses_unknown_and_missing_fields(pg_brain, name, record_type):
    pg_brain(name)
    async with calling() as call:
        result = await call("add", record_type=record_type, fields={"nope": 1})
        assert result["error"] == "invalid_fields"
        assert "nope" in result["fields"]


@pytest.mark.parametrize(
    ("name", "record_type", "field"),
    [
        ("infra", "version", "package"),
        ("infra", "environment", "role"),
        ("infra", "combo", "name"),
        ("code", "road", "slug"),
        ("app", "app", "slug"),
        ("app", "repository", "canonical_slug"),
    ],
)
async def test_add_refuses_an_existing_key(pg_brain, name, record_type, field):
    pg_brain(name)
    new = NEW[name, record_type]
    async with calling() as call:
        first = await call("add", record_type=record_type, fields=new)
        second = await call("add", record_type=record_type, fields=new)
    assert second == {"error": "duplicate", "fields": [field], "id": first["id"]}


async def test_add_names_the_record_that_holds_a_title(pg_brain):
    pg_brain("infra")
    new = NEW["infra", "lesson"]
    async with calling() as call:
        first = await call("add", record_type="lesson", fields=new)
        second = await call("add", record_type="lesson", fields=new)
    assert second == {"error": "duplicate", "fields": ["title"], "id": first["id"]}


async def test_add_answers_like_the_existing_tool(pg_brain):
    pg_brain("infra")
    async with calling() as call:
        old = await call("add_lesson", title="one", content="c")
        new = await call("add", record_type="lesson", fields={"title": "two", "content": "c"})
    assert new == old | {"id": new["id"], "title": "two"}


async def test_add_follows_the_keys_and_the_held_severities(pg_brain):
    pg_brain("infra")
    async with calling() as call:
        combo = NEW["infra", "combo"]
        mine = await call("add", record_type="combo", fields=combo)
        theirs = await call(
            "add", CONTRIBUTOR, record_type="combo", fields=combo | {"name": "other"}
        )
        rule = NEW["infra", "rule"] | {"severity": "BLOCK"}
        held = await call("add", record_type="rule", fields=rule)
        refused = await call(
            "add",
            CONTRIBUTOR,
            record_type="environment",
            fields=NEW["infra", "environment"],
        )
    assert [r["status"] for r in (mine, theirs, held)] == ["approved", "proposed", "proposed"]
    assert refused["error"] == "not_authorized"


async def test_contributor_waits_and_reviewer_decides(pg_brain):
    pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    async with calling(CONTRIBUTOR) as call:
        change = {"record_type": "lesson", "id": row.id}
        first = await call("update", **change, fields={"content": "new"})
        second = await call("delete", **change)
        assert (first["pending"], second["pending"]) == (True, True)
        assert (await call("restore", **change, version=1))["error"] == "not_authorized"
        named = {"record_type": "change", "id": first["change_id"]}
        assert (await call("approve", **named))["error"] == "not_authorized"
        listed = (await call.http.get("/api/proposed", headers={"x-brain-key": APPROVER})).json()[
            "records"
        ]
        assert [(r["record_type"], r["id"], r["title"]) for r in listed] == [
            ("change", second["change_id"], "Delete lesson: old title"),
            ("change", first["change_id"], "Update lesson: old title"),
        ]
        assert (await call("approve", APPROVER, **named))["approved"] is True
        named["id"] = second["change_id"]
        assert (await call("reject", APPROVER, **named, reason="no"))["rejected"] is True
        assert (await call("reject", APPROVER, **named, reason="no"))["error"] == "already_decided"
        (record,) = (await call("find", record_type="lesson"))["records"]
        assert record["summary"] == "new"


async def test_deleted_record_leaves_the_existing_reads(pg_brain):
    pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    async with calling() as call:
        assert len((await call("search_lessons", query="old title"))["lessons"]) == 1
        await call("delete", record_type="lesson", id=row.id)
        assert (await call("search_lessons", query="old title"))["lessons"] == []


async def test_existing_update_tool_saves_the_old_version(pg_brain):
    pg_brain("infra")
    await SAMPLES["infra", "version"].make()
    async with calling() as call:
        await call("update_version", package="pkg", canonical="9.9", reason="r")
        listed = await call("history", record_type="version", id="pkg")
    assert [v["record"]["canonical"] for v in listed["versions"]] == ["1.0"]


async def test_environment_added_with_a_real_date(pg_brain):
    from src.brains.infra.models import Environment

    pg_brain("infra")
    async with calling() as call:
        added = await call("add", record_type="environment", fields=NEW["infra", "environment"])
    async with get_session_factory()() as session:
        assert (await session.get_one(Environment, added["id"])).current_since == date(2026, 1, 2)


async def test_open_decides_changes_but_not_thoughts(pg_brain):
    """Every thought lands approved, and reads there ignore status."""
    pg_brain("open")
    row = await samples.thought()
    async with calling() as call:
        named = {"record_type": "thought", "id": str(row.id)}
        for result in (await call("approve", **named), await call("reject", **named, reason="no")):
            assert result == {"error": "unknown_record_type", "allowed": []}
    assert (await reload(row)).status == "approved"
