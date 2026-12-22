"""Tests for the x-brain-key auth middleware."""

import httpx
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from src.core.auth import make_auth_middleware

KEY = "a" * 64
EXACT = ("/api/health",)

APPROVER = "a" * 64
CONTRIB = "b" * 64


def build_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(make_auth_middleware(KEY, exact=EXACT))

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/mcp")
    async def mcp():
        return {"data": "secret"}

    return app


@pytest.fixture()
def app():
    return build_app()


@pytest.mark.asyncio
async def test_allowlisted_path_passes_without_key(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/health")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_protected_path_without_key_returns_401(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/mcp")
    assert resp.status_code == 401
    assert "error" in resp.json()


@pytest.mark.asyncio
async def test_protected_path_with_correct_key_in_query_returns_200(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get(f"/mcp?key={KEY}")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_protected_path_with_correct_key_in_header_returns_200(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/mcp", headers={"x-brain-key": KEY})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_wrong_key_returns_401(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/mcp", headers={"x-brain-key": "b" * 64})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_exact_match_does_not_exempt_subpath():
    """EXACT semantics: /register exempt, /register/foo must return 401."""
    exact_app = FastAPI()
    exact_app.add_middleware(make_auth_middleware(KEY, exact=("/register",), prefixes=()))

    @exact_app.get("/register")
    async def reg():
        return {"ok": True}

    @exact_app.get("/register/foo")
    async def reg_foo():
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=exact_app), base_url="http://testserver"
    ) as client:
        resp_exact = await client.get("/register")
        resp_sub = await client.get("/register/foo")

    assert resp_exact.status_code == 200, "/register should be exempt"
    assert resp_sub.status_code == 401, "/register/foo must NOT be exempt under exact matching"


@pytest.mark.asyncio
async def test_prefix_match_exempts_subpath():
    """PREFIX semantics: /.well-known/ in prefixes exempts /.well-known/x."""
    prefix_app = FastAPI()
    prefix_app.add_middleware(make_auth_middleware(KEY, exact=(), prefixes=("/.well-known/",)))

    @prefix_app.get("/.well-known/jwks.json")
    async def jwks():
        return {"keys": []}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=prefix_app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/.well-known/jwks.json")

    assert resp.status_code == 200, "/.well-known/jwks.json should be exempt via prefix"


def _client(contributor_key=None):
    async def ok(request):
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/x", ok)])
    app.add_middleware(make_auth_middleware(APPROVER, contributor_key, ("/health",), ()))
    return TestClient(app)


def test_approver_key_accepted():
    assert _client().get("/x", headers={"x-brain-key": APPROVER}).status_code == 200


def test_no_key_rejected():
    assert _client().get("/x").status_code == 401


def test_contributor_key_accepted_when_configured():
    assert _client(CONTRIB).get("/x", headers={"x-brain-key": CONTRIB}).status_code == 200


def test_contributor_key_rejected_when_not_configured():
    assert _client(None).get("/x", headers={"x-brain-key": CONTRIB}).status_code == 401


SECOND = "d" * 64


def _client_with_second(second_key=SECOND, use=None):
    async def ok(request):
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/x", ok), Route("/api/second-key", ok)])
    app.add_middleware(
        make_auth_middleware(
            APPROVER,
            CONTRIB,
            ("/health",),
            (),
            second_key=second_key,
            second_key_use=use,
        )
    )
    return TestClient(app)


def test_second_key_accepted_like_the_main_key():
    client = _client_with_second()
    assert client.get("/x", headers={"x-brain-key": SECOND}).status_code == 200
    assert client.get("/x", headers={"x-brain-key": APPROVER}).status_code == 200
    assert client.get("/x", headers={"x-brain-key": "e" * 64}).status_code == 401


def test_second_key_rejected_when_not_passed():
    assert _client().get("/x", headers={"x-brain-key": SECOND}).status_code == 401


def test_second_key_use_is_noted_only_for_the_second_key_and_not_on_its_own_path():
    class Spy:
        def __init__(self):
            self.calls = []

        def note(self, path, user_agent):
            self.calls.append((path, user_agent))

    spy = Spy()
    client = _client_with_second(use=spy)
    client.get("/x", headers={"x-brain-key": APPROVER, "user-agent": "m"})
    client.get("/x", headers={"x-brain-key": CONTRIB, "user-agent": "c"})
    client.get("/api/second-key", headers={"x-brain-key": SECOND, "user-agent": "s"})
    assert spy.calls == []
    client.get("/x?key=" + SECOND, headers={"user-agent": "s"})
    assert spy.calls == [("/x", "s")]
