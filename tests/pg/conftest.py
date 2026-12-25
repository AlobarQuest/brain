"""A real Postgres for tests: triggers, pgvector, and constraint errors don't exist in SQLite.

Uses the server at TEST_POSTGRES_URL when it is set, and otherwise starts one container for the
session. With neither, the tests fail: a skipped database test would look like a pass.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType
from urllib.parse import urlsplit

import asyncpg
import pytest

BRAINS = ("app", "infra", "open", "code")
IMAGE = "pgvector/pgvector:pg16"
_START_TIMEOUT_S = 60


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _run_sql(server: str, *statements: str) -> None:
    """Run each statement on its own, from a thread so a test's event loop can be running."""

    async def run() -> None:
        conn = await asyncpg.connect(server, timeout=2)
        try:
            for statement in statements:
                await conn.execute(statement)
        finally:
            await conn.close()

    with ThreadPoolExecutor(1) as pool:
        pool.submit(lambda: asyncio.run(run())).result()


def _wait_until_ready(url: str) -> None:
    deadline = time.monotonic() + _START_TIMEOUT_S
    while True:
        try:
            _run_sql(url, "SELECT 1")
            return
        except OSError, asyncpg.PostgresError, asyncpg.InterfaceError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


@pytest.fixture(scope="session")
def pg_server() -> Iterator[str]:
    if url := os.environ.get("TEST_POSTGRES_URL"):
        yield url
        return
    name = f"brain-tests-{uuid.uuid4().hex[:8]}"
    _docker(
        *("run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=test"),
        *("-p", "127.0.0.1::5432", IMAGE, "-c", "fsync=off"),
    )
    try:
        port = _docker("port", name, "5432/tcp").rsplit(":", 1)[1]
        url = f"postgresql://postgres:test@127.0.0.1:{port}/postgres"
        _wait_until_ready(url)
        yield url
    finally:
        _docker("rm", "-f", name)


def _env(server: str, brain: str, database: str) -> dict[str, str]:
    parts = urlsplit(server)
    return {
        "BRAIN_TYPE": brain,
        "MCP_ACCESS_KEY": "a" * 64,
        "CONTRIBUTOR_KEY": "c" * 64,
        "POSTGRES_HOST": parts.hostname or "",
        "POSTGRES_PORT": str(parts.port or 5432),
        "POSTGRES_USER": parts.username or "",
        "POSTGRES_PASSWORD": parts.password or "",
        "POSTGRES_DB": database,
    }


def alembic(env: dict[str, str], *args: str) -> str:
    config = f"src/brains/{env['BRAIN_TYPE']}/alembic.ini"
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", config, *args],
        env={**os.environ, "PYTHONPATH": ".", **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture(scope="session")
def pg_template(pg_server) -> Callable[[str], str]:
    """The name of a migrated, empty database for a brain, built on first use."""
    built: dict[str, str] = {}

    def template(brain: str) -> str:
        if brain not in built:
            name = f"template_{brain}_{uuid.uuid4().hex[:8]}"
            _run_sql(pg_server, f'CREATE DATABASE "{name}"')
            alembic(_env(pg_server, brain, name), "upgrade", "head")
            built[brain] = name
        return built[brain]

    return template


@pytest.fixture
async def pg_brain(pg_server, pg_template, monkeypatch):
    """Point the settings at a fresh, migrated database, and return the brain's module."""
    created: list[str] = []

    def use(brain: str) -> ModuleType:
        name = f"test_{uuid.uuid4().hex[:12]}"
        _run_sql(pg_server, f'CREATE DATABASE "{name}" TEMPLATE "{pg_template(brain)}"')
        created.append(name)
        for key, value in _env(pg_server, brain, name).items():
            monkeypatch.setenv(key, value)
        return importlib.import_module(f"src.brains.{brain}")

    yield use
    if created:
        from src.core.db import get_engine

        await get_engine().dispose()
        _run_sql(pg_server, *(f'DROP DATABASE "{name}" WITH (FORCE)' for name in created))


@pytest.fixture(autouse=True)
def fake_openrouter(monkeypatch):
    """Embeddings, metadata, and the address book without the network. Set ``fake["error"]`` to make it fail."""
    from src.brains.app.services import onboarding
    from src.brains.app.tools import knowledge
    from src.brains.open.tools import thoughts
    from src.core import address_guard
    from src.core.address_guard import AddressBook

    fake: dict = {"error": None}

    class Client:
        async def embed(self, _text: str) -> list[float]:
            if fake["error"]:
                raise fake["error"]
            return [0.5] * 1536

    async def metadata(_text: str) -> dict:
        return {"topics": ["new"], "type": "idea"}

    monkeypatch.setattr(address_guard, "_cache", (float("inf"), AddressBook({}, {})))

    async def classify(_content: str, _hint: str) -> str:
        return "architecture"

    for module in (knowledge, onboarding):
        monkeypatch.setattr(module, "embed", Client().embed)
        monkeypatch.setattr(module, "extract_metadata", metadata)
    monkeypatch.setattr(onboarding, "classify_chunk", classify)
    monkeypatch.setattr(thoughts, "get_embeddings_client", lambda _settings: Client())
    monkeypatch.setattr(thoughts, "_extract_metadata", metadata)
    return fake
