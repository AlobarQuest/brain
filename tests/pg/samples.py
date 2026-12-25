"""One example of every record type, for tests that must hold for all of them."""

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
import sqlalchemy as sa

from src.core.address_guard import AddressBook
from src.core.db import get_session_factory
from src.core.history import RecordHistory
from src.core.record_service import RecordService

VECTOR = [0.25] * 1536
NEW_VECTOR = [0.5] * 1536  # what the fake embedding client returns
GOVERNED = {"status": "approved", "authority": "informational", "applicability": {}}


@dataclass(frozen=True)
class Sample:
    make: Callable[[], Awaitable[Any]]  # stores the record, and any it needs
    fields: dict[str, Any]  # an update that changes it


async def save(row: Any) -> Any:
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


def service(brain, book: AddressBook | None = None) -> RecordService:
    async def address_book() -> AddressBook | None:
        return book

    return RecordService(brain.records, address_book)


async def versions() -> list[RecordHistory]:
    async with get_session_factory()() as session:
        return list(await session.scalars(sa.select(RecordHistory).order_by(RecordHistory.id)))


async def reload(row):
    async with get_session_factory()() as session:
        return await session.get_one(type(row), row.id)


async def road(slug: str = "road-a"):
    from src.brains.code.models import Road

    return await save(Road(slug=slug, name="Road", category="api", status="paved", summary="s"))


async def _code(model: str, **values: Any):
    from src.brains.code import models

    await road()
    return await save(getattr(models, model)(road_slug="road-a", **GOVERNED, **values))


async def _infra(model: str, **values: Any):
    from src.brains.infra import models

    return await save(getattr(models, model)(**values))


async def app(slug: str = "app-a"):
    from src.brains.app.models import App

    return await save(App(slug=slug, name="App", tech_stack={"a": 1}, tags=["t"]))


async def chunk(content: str = "old text", **values: Any):
    from src.brains.app.models import App, AppKnowledge
    from src.brains.app.services.hash import compute_content_hash
    from src.core.record_store import find

    brain = importlib.import_module("src.brains.app")
    owner: App = await find(brain.records["app"], "app-a", "slug") or await app()
    return await save(
        AppKnowledge(
            app_id=owner.id,
            app_slug=owner.slug,
            knowledge_type="architecture",
            content=content,
            content_hash=compute_content_hash(content),
            embedding=VECTOR,
            metadata_={"topics": ["old"]},
            **(GOVERNED | values),
        )
    )


async def _repository():
    from src.brains.app.models import Repository

    return await save(Repository(canonical_slug="o/r", github_repo="O/r"))


async def thought(content: str = "old thought"):
    from src.brains.open.models import Thought

    return await save(Thought(content=content, embedding=VECTOR, metadata_={}, **GOVERNED))


SAMPLES: dict[tuple[str, str], Sample] = {
    ("infra", "rule"): Sample(
        lambda: _infra(
            "Rule",
            severity="WARN",
            category="c",
            rule="old rule",
            reason="r",
            check={"kind": "x"},
            **GOVERNED,
        ),
        {"rule": "new rule"},
    ),
    ("infra", "lesson"): Sample(
        lambda: _infra("Lesson", title="old title", content="c", tags=["a"], **GOVERNED),
        {"title": "new title"},
    ),
    ("infra", "combo"): Sample(
        lambda: _infra(
            "Combo", name="combo-a", description="d", packages={"a": "1"}, ecosystem="x", **GOVERNED
        ),
        {"description": "new description"},
    ),
    ("infra", "version"): Sample(
        lambda: _infra("Version", package="pkg", canonical="1.0", reason="r"), {"canonical": "2.0"}
    ),
    ("infra", "environment"): Sample(
        lambda: _infra(
            "Environment",
            role="prod-x",
            description="d",
            provider="old host",
            location="l",
            addresses={"ipv4": "192.0.2.1"},
            current_since=date(2026, 1, 2),
        ),
        {"location": "new location"},
    ),
    ("code", "road"): Sample(road, {"summary": "new summary"}),
    ("code", "rule"): Sample(
        lambda: _code("Rule", category="api", severity="WARN", rule="old rule", reason="r"),
        {"rule": "new rule"},
    ),
    ("code", "lesson"): Sample(
        lambda: _code("Lesson", title="old title", content="c"), {"title": "new title"}
    ),
    ("code", "exemplar"): Sample(
        lambda: _code("Exemplar", label="old label", location="l"), {"label": "new label"}
    ),
    ("app", "app"): Sample(app, {"description": "new description"}),
    ("app", "repository"): Sample(
        _repository,
        {"default_branch_landing": "inert", "default_branch_landing_evidence": "read ci.yml"},
    ),
    ("app", "app_knowledge"): Sample(chunk, {"content": "new text"}),
    ("open", "thought"): Sample(thought, {"content": "new thought"}),
}
EVERY_TYPE = pytest.mark.parametrize(("name", "record_type"), list(SAMPLES))
