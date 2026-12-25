"""Many agents and apps call the brains, so no existing tool or route may change shape.

The snapshot was taken from commit c94d07b. Adding a tool or a route is fine. Change the
snapshot only when a caller-visible change is intended, and name it in the pull request.
"""

import json
from pathlib import Path

import pytest

from src.core.app import create_app
from src.core.registry import load_brain

SNAPSHOT = json.loads(Path(__file__).with_name("public_contract.json").read_text())


async def public_surface(name: str) -> dict:
    from fastmcp import FastMCP

    from src.core.config import BrainType

    brain = load_brain(BrainType(name))
    mcp = FastMCP("contract")
    brain.register(mcp)
    routes = [
        f"{method} {route.path}"
        for route in create_app(brain).routes
        if route.path.startswith("/api/")
        for method in sorted(getattr(route, "methods", None) or [])
    ]
    return {"tools": {t.name: t.parameters for t in await mcp.list_tools()}, "routes": routes}


@pytest.mark.parametrize("name", sorted(SNAPSHOT))
async def test_existing_tools_and_routes_are_unchanged(name, monkeypatch):
    for key, value in {
        "BRAIN_TYPE": name,
        "MCP_ACCESS_KEY": "a" * 64,
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "POSTGRES_HOST": "h",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
    }.items():
        monkeypatch.setenv(key, value)
    now = await public_surface(name)
    then = SNAPSHOT[name]
    assert {t: now["tools"].get(t) for t in then["tools"]} == then["tools"]
    assert set(then["routes"]) <= set(now["routes"])
