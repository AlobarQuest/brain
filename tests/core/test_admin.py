"""The admin screen, against a stub brain on SQLite, and each real brain's registry."""

import importlib
import json
import re

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import src.core.governance as governance
from src.core import changes
from src.core import record_store as store
from src.core.admin import audit, forms
from src.core.admin.app import create_admin_app, router
from src.core.admin.markup import Markup, html
from src.core.admin.tools import DELETE_TOOL, ToolRunner, is_write
from src.core.governance import (
    GovernanceMixin,
    acting_as_approver,
    governance_check_constraints,
    register_governance_tools,
    require_approver,
)
from src.core.records import RecordType, ToolTarget, governed_models
from src.core.registry import Capabilities

KEY = "a" * 64
BRAINS = ("app", "infra", "open", "code")
ORIGIN = {"origin": "http://admin:8101"}


class _Base(DeclarativeBase):
    pass


class _Lesson(_Base, GovernanceMixin):
    __tablename__ = "lessons"
    __table_args__ = governance_check_constraints("lessons")
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(sa.Text)
    content: Mapped[str] = mapped_column(sa.Text)


class _Note(_Base):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    body: Mapped[str] = mapped_column(sa.Text)


class _StubBrain:
    capabilities = Capabilities()
    records = {
        "lesson": RecordType(_Lesson, lambda r: r.title, lambda r: r.content, delete="deprecate"),
        "note": RecordType(_Note, lambda r: r.body, lambda r: None, delete="permanent"),
    }
    tool_targets = {"add_note": ToolTarget("note")}

    def register(self, mcp) -> None:
        register_governance_tools(mcp, governed_models(self.records))

        @mcp.tool()
        async def add_note(body: str, tags: list[str] | None = None, loud: bool | None = None):
            from src.core.db import get_session_factory

            if not require_approver():
                return {"error": "not_authorized"}
            async with get_session_factory()() as session:
                note = _Note(body=body)
                session.add(note)
                await session.commit()
                return {"id": note.id, "tags": tags, "loud": loud}

        @mcp.tool()
        async def add_broken() -> dict:
            raise RuntimeError("boom")


@pytest.fixture
def settings(monkeypatch):
    for name, value in {
        "BRAIN_TYPE": "infra",
        "MCP_ACCESS_KEY": KEY,
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "POSTGRES_HOST": "h",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
async def client(settings):
    from src.core.db import get_engine

    async with get_engine().begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
        await conn.run_sync(audit.Base.metadata.create_all)
        await conn.run_sync(changes.Base.metadata.create_all)
    app = create_admin_app(_StubBrain())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://admin:8101", headers=ORIGIN
    ) as c:
        yield c
    await get_engine().dispose()


async def _seed(*rows):
    from src.core.db import get_session_factory

    async with get_session_factory()() as session:
        session.add_all(rows)
        await session.commit()


async def _log() -> list[dict]:
    rows, _ = await store.list_records(audit.RECORD)
    return [store.as_dict(r) for r in reversed(rows)]


async def _lesson(id: int) -> _Lesson | None:
    return await store.find(_StubBrain.records["lesson"], id)


# --- the approver path ----------------------------------------------------


def test_approver_path_is_closed_by_default_and_after_use():
    assert require_approver() is False
    with pytest.raises(ValueError), acting_as_approver():
        assert require_approver() is True
        raise ValueError
    assert require_approver() is False


def test_only_the_admin_tool_runner_opens_the_approver_path():
    import pathlib

    src = pathlib.Path(governance.__file__).parents[1]
    users = {
        str(p.relative_to(src))
        for p in src.rglob("*.py")
        if "acting_as_approver()" in p.read_text()
    }
    assert users == {"core/governance.py", "core/admin/tools.py"}


# --- the public app -------------------------------------------------------


@pytest.mark.parametrize("brain_type", BRAINS)
async def test_public_app_serves_no_admin_route(settings, brain_type):
    from src.core.app import create_app

    app = create_app(importlib.import_module(f"src.brains.{brain_type}"))
    paths = {r.path.replace("{name}", "approve").replace("{record_id}", "1") for r in router.routes}
    assert {"/pending", "/tools/approve", "/records/approve/1"} <= paths
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://public",
        headers={"x-brain-key": KEY, "origin": "http://public"},
    ) as c:
        for path in paths:
            assert (await c.get(path)).status_code == 404, path
            assert (await c.post(path)).status_code == 404, path
    await app.state.engine.dispose()


@pytest.mark.parametrize("brain_type", BRAINS)
async def test_public_tools_exclude_the_admin_only_delete(brain_type):
    from fastmcp import FastMCP

    mcp = FastMCP("t")
    importlib.import_module(f"src.brains.{brain_type}").register(mcp)
    assert DELETE_TOOL not in {t.name for t in await mcp.list_tools()}


# --- each real brain's registry -------------------------------------------


@pytest.mark.parametrize("brain_type", BRAINS)
async def test_every_write_tool_declares_a_known_record_type(brain_type):
    runner = ToolRunner(importlib.import_module(f"src.brains.{brain_type}"))
    for tool in await runner.tools():
        if not is_write(tool.name):
            continue
        target = runner._targets.get(tool.name)
        assert target is not None, f"{tool.name} has no ToolTarget"
        properties = tool.parameters["properties"]
        if target.record_type is None:
            assert "record_type" in properties
        else:
            assert target.key in store.columns(runner.records[target.record_type].model)
        if target.only_if:
            assert target.only_if in properties
        # A mistyped arg would make a removal skip its confirm step.
        assert not target.removes or target.arg in properties


@pytest.mark.parametrize("brain_type", BRAINS)
async def test_every_brain_can_delete_something_and_forms_render(brain_type):
    runner = ToolRunner(importlib.import_module(f"src.brains.{brain_type}"))
    names = {t.name for t in await runner.tools()}
    deletes = {r.delete for r in runner.records.values()} - {None}
    assert deletes
    assert {"deprecate": "deprecate", "permanent": DELETE_TOOL}[deletes.pop()] in names
    for tool in await runner.tools():
        assert len(forms.fields(tool.parameters)) == len(tool.parameters.get("properties", {}))


# --- pending --------------------------------------------------------------


async def test_pending_shows_the_full_text_escaped(client):
    long = "<script>x</script>" + "y" * 900 + "END"
    await _seed(
        _Lesson(id=1, title="t", content=long, status="proposed"),
        _Lesson(id=2, title="settled", content="c", status="approved"),
    )
    page = (await client.get("/pending")).text
    assert "&lt;script&gt;x" in page and "<script>" not in page
    assert "END" in page
    assert "settled" not in page


async def test_approve_records_devon_and_returns_to_pending(client):
    await _seed(_Lesson(id=1, title="t", content="c", status="proposed"))
    r = await client.post(
        "/tools/approve", data={"record_type": "lesson", "id": "1", "_from": "pending"}
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/pending?done=")
    row = await _lesson(1)
    assert (row.status, row.reviewed_by) == ("approved", governance.APPROVER_IDENTITY)
    [entry] = await _log()
    assert (entry["tool"], entry["record_type"], entry["record_id"], entry["outcome"]) == (
        "approve",
        "lesson",
        "1",
        "ok",
    )
    assert entry["before"]["status"] == "proposed"


@pytest.mark.parametrize("kind", governance.ACK_REQUIRED_KINDS)
async def test_blocking_conflict_needs_acknowledgement(client, kind):
    await _seed(
        _Lesson(
            id=1, title="t", content="c", status="proposed", conflict_kind=kind, conflict_note="why"
        )
    )
    page = (await client.get("/pending")).text
    assert "acknowledge_conflict" in page and "why" in page
    form = {"record_type": "lesson", "id": "1"}
    assert (await client.post("/tools/approve", data=form)).status_code == 422
    assert (await _lesson(1)).status == "proposed"
    await client.post("/tools/approve", data={**form, "acknowledge_conflict": "true"})
    assert (await _lesson(1)).status == "approved"
    assert [e["outcome"] for e in await _log()] == ["failed", "ok"]


async def test_reject_needs_a_reason(client):
    await _seed(_Lesson(id=1, title="t", content="c", status="proposed"))
    form = {"record_type": "lesson", "id": "1", "_confirm": "yes"}
    assert (await client.post("/tools/reject", data=form)).status_code == 422
    assert (await _lesson(1)).status == "proposed"
    assert await _log() == []
    await client.post("/tools/reject", data={**form, "reason": "stale"})
    row = await _lesson(1)
    assert (row.status, row.conflict_note) == ("deprecated", "REJECTED: stale")


# --- browse ---------------------------------------------------------------


async def test_list_filters_by_status_and_text(client):
    await _seed(
        _Lesson(id=1, title="alpha", content="100% sure", status="approved"),
        _Lesson(id=2, title="beta", content="c", status="deprecated"),
    )
    page = (await client.get("/records/lesson?status=approved")).text
    assert "alpha" in page and "beta" not in page
    page = (await client.get("/records/lesson", params={"q": "100%"})).text
    assert "alpha" in page and "beta" not in page


async def test_list_pages(client):
    await _seed(*(_Note(id=i, body=f"note-{i:03}") for i in range(1, store.PAGE_SIZE + 2)))
    first = (await client.get("/records/note")).text
    assert "note-051" in first and "note-001" not in first and "page=2" in first
    second = (await client.get("/records/note?page=2")).text
    assert "note-001" in second and "page=3" not in second


@pytest.mark.parametrize(
    "path",
    [
        "/records/nope",
        "/records/lesson/9",
        "/records/lesson/abc",
        f"/records/lesson/{2**70}",
        "/tools/nope",
    ],
)
async def test_unknown_things_are_404(client, path):
    assert (await client.get(path)).status_code == 404


# --- tools ----------------------------------------------------------------


async def test_add_runs_the_tool_as_approver_and_logs_the_new_id(client):
    from src.core.db import get_engine

    r = await client.post(
        "/tools/add_note", data={"body": "one\r\ntwo", "tags": "a\r\nb\r\n", "loud": ""}
    )
    assert r.status_code == 200
    [entry] = await _log()
    assert (entry["record_type"], entry["record_id"]) == ("note", "1")
    assert entry["arguments"] == {"body": "one\ntwo", "tags": ["a", "b"]}
    assert entry["result"]["loud"] is None
    # SQL NULL, not a JSON null: "added" and "had no copy" must be findable with IS NULL.
    async with get_engine().connect() as conn:
        found = await conn.scalar(sa.text("SELECT count(*) FROM admin_log WHERE before IS NULL"))
    assert found == 1


async def test_permanent_delete_confirms_first_and_keeps_a_copy(client):
    await _seed(_Note(id=1, body="precious"))
    form = {"record_type": "note", "id": "1"}
    page = await client.post(f"/tools/{DELETE_TOOL}", data=form)
    assert "precious" in page.text and "Confirm" in page.text
    note = _StubBrain.records["note"]
    assert await store.find(note, 1) is not None and await _log() == []

    hidden = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', page.text))
    await client.post(f"/tools/{DELETE_TOOL}", data=hidden)
    assert await store.find(note, 1) is None
    [entry] = await _log()
    assert entry["before"] == {"id": 1, "body": "precious"}


async def test_permanent_delete_refuses_a_governed_type(client):
    await _seed(_Lesson(id=1, title="t", content="c", status="approved"))
    form = {"record_type": "lesson", "id": "1", "_confirm": "yes"}
    assert (await client.post(f"/tools/{DELETE_TOOL}", data=form)).status_code == 422
    assert await _lesson(1) is not None


async def test_confirm_for_a_missing_record_runs_nothing(client):
    r = await client.post("/tools/deprecate", data={"record_type": "lesson", "id": "7"})
    assert "There is no lesson 7" in r.text and "Confirm deprecate</button>" not in r.text
    assert await _log() == []


async def test_a_tool_that_raises_is_logged_as_failed(client):
    r = await client.post("/tools/add_broken")
    assert r.status_code == 422 and "boom" in r.text
    assert [e["outcome"] for e in await _log()] == ["failed"]


@pytest.mark.parametrize("origin", ["http://evil.example", "null", None])
async def test_posts_from_elsewhere_are_refused(client, origin):
    client.headers.pop("origin")
    headers = {"origin": origin} if origin else {}
    r = await client.post("/tools/add_note", data={"body": "x"}, headers=headers)
    assert r.status_code == 403
    assert await _log() == []


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("ovh-vps1:8101", 200),
        ("100.92.138.19:8101", 200),
        ("[fd7a:115c:a1e0::1]:8101", 200),
        ("ovh-vps1.example.ts.net:8101", 200),
        ("evil.example:8101", 421),
        ("evilts.net:8101", 421),
    ],
)
async def test_a_rebound_domain_can_neither_read_nor_write(client, host, status):
    headers = {"host": host, "origin": f"http://{host}"}
    assert (await client.get("/tools", headers=headers)).status_code == status
    r = await client.post("/tools/add_note", data={"body": "x"}, headers=headers)
    assert r.status_code == status


@pytest.mark.parametrize("status", governance.VALID_STATUSES)
def test_app_knowledge_status_sets_is_active(status):
    from src.brains.app.models import AppKnowledge

    assert AppKnowledge(status=status).is_active is (status in ("proposed", "approved"))


async def test_only_if_gates_the_removal(monkeypatch):
    brain = importlib.import_module("src.brains.app")
    assert brain.tool_targets["onboard_app"].only_if == "replace_existing"

    class Stub(_StubBrain):
        tool_targets = {"add_note": ToolTarget("note", arg="body", removes=True, only_if="loud")}

    found = object()

    async def find(record, value, key):
        return found if value == "old" else None

    monkeypatch.setattr(store, "find", find)
    runner = ToolRunner(Stub())
    assert (await runner.affected("add_note", {"body": "old"})).removes is False
    assert (await runner.affected("add_note", {"body": "old", "loud": True})).removes is True
    # Nothing to replace, so nothing to confirm: the call only adds.
    assert (await runner.affected("add_note", {"body": "new", "loud": True})).removes is False


# --- forms and markup -----------------------------------------------------


def _field(schema, required=False):
    [field] = forms.fields({"properties": {"x": schema}, "required": ["x"] if required else []})
    return field


def test_field_kinds():
    def nullable(schema):
        return {"anyOf": [schema, {"type": "null"}]}

    assert _field({"type": "string"}).kind == "text"
    assert _field({"anyOf": [{"type": "integer"}, {"type": "string"}]}).kind == "text"
    assert _field(nullable({"type": "boolean"})).kind == "bool"
    assert _field(nullable({"type": "array", "items": {"type": "string"}})).kind == "lines"
    assert _field(nullable({"type": "array", "items": {"type": "object"}})).kind == "json"
    assert _field(nullable({"type": "object"})).kind == "json"


def test_parse_reports_bad_values():
    for schema, raw in (({"type": "object"}, "{"), ({"type": "boolean"}, "maybe")):
        with pytest.raises(forms.FormError):
            forms.parse([_field(schema)], {"x": raw})
    with pytest.raises(forms.FormError):
        forms.parse([_field({"type": "string"}, required=True)], {"x": " "})


def test_parse_object():
    assert forms.parse([_field({"type": "object"})], {"x": json.dumps({"a": 1})}) == {"x": {"a": 1}}


def test_markup_escapes_everything_but_markup():
    value = '"<b>&'
    assert html(t'<a title="{value}">{Markup("<i>")}{None}{[value]}</a>') == (
        '<a title="&quot;&lt;b&gt;&amp;"><i>&quot;&lt;b&gt;&amp;</a>'
    )
