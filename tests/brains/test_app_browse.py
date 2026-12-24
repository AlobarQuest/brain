"""App inventory browsing uses an independent, strictly read-only credential."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import src.brains.app.browse as browse
from src.core.app import create_app
from src.core.config import get_settings

APPROVER = "a" * 64
CONTRIBUTOR = "b" * 64
READ = "c" * 64
BROWSE = "e" * 64
HEADER = {"x-brain-key": BROWSE}


@pytest.fixture
async def pilot(monkeypatch):
    monkeypatch.setenv("BRAIN_TYPE", "app")
    monkeypatch.setenv("MCP_ACCESS_KEY", APPROVER)
    monkeypatch.setenv("CONTRIBUTOR_KEY", CONTRIBUTOR)
    monkeypatch.setenv("READ_KEY", READ)
    monkeypatch.setenv("BROWSE_KEY", BROWSE)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_USER", "u")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p")
    monkeypatch.setenv("POSTGRES_DB", "d")
    get_settings.cache_clear()

    app = SimpleNamespace(
        slug="test-app",
        name="Test App",
        description="Example",
        tech_stack={},
        repo_path=None,
        deployment_url=None,
        github_repo="example/test",
        environments=[],
        status="active",
        tags=["test"],
        onboarding_status="complete",
        last_onboarded_at=None,
        created_at=None,
    )
    apps = SimpleNamespace(
        list_apps=AsyncMock(return_value=[{"slug": "test-app", "name": "Test App"}]),
        get_app=AsyncMock(return_value=app),
        list_repositories=AsyncMock(return_value=[{"github_repo": "example/no-deployment"}]),
        resolve_default_branch_landing=AsyncMock(
            return_value={"landing": "inert", "evidence": "Verified example"}
        ),
    )
    knowledge = SimpleNamespace(
        count_by_type=AsyncMock(return_value={"architecture": 2}),
        list_knowledge=AsyncMock(return_value=[{"id": "example", "content": "Knowledge"}]),
    )

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(browse, "get_session_factory", lambda: FakeSession)
    monkeypatch.setattr(browse, "AppRepository", lambda session: apps)
    monkeypatch.setattr(browse, "KnowledgeRepository", lambda session: knowledge)

    server = create_app()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server), base_url="http://testserver"
        ) as client:
            yield client, apps, knowledge
    finally:
        await server.state.engine.dispose()
        get_settings.cache_clear()


async def test_real_routes_and_shapes(pilot):
    client, apps, knowledge = pilot
    response = await client.get("/api/browse/apps?status=active", headers=HEADER)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert datetime.fromisoformat(response.json()["retrieved_at"]).tzinfo == UTC
    assert response.json()["apps"][0]["slug"] == "test-app"
    apps.list_apps.assert_awaited_once_with(status="active")

    response = await client.get("/api/browse/app?slug=test-app", headers=HEADER)
    assert response.status_code == 200
    assert response.json()["app"]["coverage"]["architecture"] == 2
    assert response.json()["app"]["default_branch_landing"] == "inert"
    response = await client.get("/api/browse/repositories", headers=HEADER)
    assert response.json()["repositories"] == [{"github_repo": "example/no-deployment"}]
    response = await client.get(
        "/api/browse/repository", params={"github_repo": "example/test"}, headers=HEADER
    )
    assert response.json()["repository"]["evidence"] == "Verified example"
    response = await client.get(
        "/api/browse/knowledge",
        params={"app_slug": "test-app", "status": "all", "limit": 10, "offset": 20},
        headers=HEADER,
    )
    assert response.status_code == 200
    assert response.json()["chunks"][0]["content"] == "Knowledge"
    assert response.json()["offset"] == 20
    knowledge.list_knowledge.assert_awaited_once_with(
        app_slug="test-app",
        knowledge_type=None,
        active_only=False,
        statuses=browse.ALL_STATUSES,
        limit=10,
        offset=20,
    )


@pytest.mark.parametrize("key", [None, READ, "f" * 64])
@pytest.mark.parametrize("path", browse.BROWSE_PATHS)
async def test_browse_rejects_anonymous_legacy_read_and_unknown_keys(pilot, key, path):
    client, apps, _ = pilot
    response = await client.get(path, headers={"x-brain-key": key} if key else {})
    assert response.status_code == 401
    apps.list_apps.assert_not_awaited()


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/apps/resolve"),
        ("GET", "/api/apps/default-branch-landing"),
        ("GET", "/api/proposed"),
        ("GET", "/api/second-key"),
        ("GET", "/api/browse/apps/extra"),
        ("POST", "/api/browse/apps"),
        ("PATCH", "/api/browse/app"),
        ("DELETE", "/api/browse/knowledge"),
        ("POST", "/mcp"),
        ("POST", "/mcp/"),
        ("GET", "/mcp"),
    ],
)
async def test_browse_key_cannot_reach_other_or_mutating_paths(pilot, method, path):
    client, _, _ = pilot
    assert (await client.request(method, path, headers=HEADER)).status_code == 401


async def test_query_string_browse_key_rejected(pilot):
    client, _, _ = pilot
    assert (await client.get("/api/browse/apps", params={"key": BROWSE})).status_code == 401


@pytest.mark.parametrize(
    "query",
    [
        "app_slug=test-app&limit=0",
        "app_slug=test-app&limit=101",
        "app_slug=test-app&offset=-1",
        "app_slug=test-app&status=bogus",
        "app_slug=test-app&knowledge_type=bogus",
        "app_slug=",
    ],
)
async def test_query_validates_before_database_access(pilot, query):
    client, apps, knowledge = pilot
    response = await client.get("/api/browse/knowledge?" + query, headers=HEADER)
    assert response.status_code == 422
    apps.get_app.assert_not_awaited()
    knowledge.list_knowledge.assert_not_awaited()


async def test_unknown_app_is_distinct_from_empty_knowledge(pilot):
    client, apps, knowledge = pilot
    apps.get_app.return_value = None
    assert (await client.get("/api/browse/app?slug=missing", headers=HEADER)).status_code == 404
    assert (
        await client.get("/api/browse/knowledge?app_slug=missing", headers=HEADER)
    ).status_code == 404
    knowledge.list_knowledge.assert_not_awaited()
