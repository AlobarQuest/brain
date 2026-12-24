"""Read-only inventory views for the human-facing Program Office adapter."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Response

from src.brains.app.repositories.apps import AppRepository
from src.brains.app.repositories.knowledge import KnowledgeRepository
from src.brains.app.services.classifier import KNOWLEDGE_TYPES
from src.brains.app.tools.apps import serialize_app_profile
from src.core.db import get_session_factory
from src.core.governance import (
    STATUS_APPROVED,
    STATUS_DEPRECATED,
    STATUS_PROPOSED,
    STATUS_SUPERSEDED,
)

BROWSE_PATHS = (
    "/api/browse/apps",
    "/api/browse/app",
    "/api/browse/repositories",
    "/api/browse/repository",
    "/api/browse/knowledge",
)
ALL_STATUSES = (STATUS_APPROVED, STATUS_PROPOSED, STATUS_DEPRECATED, STATUS_SUPERSEDED)


def _fresh(response: Response, **data) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"retrieved_at": datetime.now(UTC).isoformat(), **data}


def register_browse_routes(app: FastAPI) -> None:
    @app.get(BROWSE_PATHS[0])
    async def browse_apps(
        response: Response,
        status: Literal["active", "archived", "in-progress", "paused"] | None = None,
    ):
        async with get_session_factory()() as session:
            apps = await AppRepository(session).list_apps(status=status)
        return _fresh(response, apps=apps)

    @app.get(BROWSE_PATHS[1])
    async def browse_app(response: Response, slug: Annotated[str, Query(min_length=1)]):
        async with get_session_factory()() as session:
            apps = AppRepository(session)
            record = await apps.get_app(slug)
            if record is None:
                raise HTTPException(status_code=404, detail="App not found")
            counts = await KnowledgeRepository(session).count_by_type(slug)
            coverage = {kind: counts.get(kind, 0) for kind in KNOWLEDGE_TYPES}
            landing = (
                await apps.resolve_default_branch_landing(record.github_repo)
                if record.github_repo
                else None
            )
            profile = serialize_app_profile(record, coverage, landing)
        return _fresh(response, app=profile)

    @app.get(BROWSE_PATHS[2])
    async def browse_repositories(response: Response):
        async with get_session_factory()() as session:
            repositories = await AppRepository(session).list_repositories()
        return _fresh(response, repositories=repositories)

    @app.get(BROWSE_PATHS[3])
    async def browse_repository(
        response: Response, github_repo: Annotated[str, Query(min_length=1)]
    ):
        async with get_session_factory()() as session:
            record = await AppRepository(session).resolve_default_branch_landing(github_repo)
        return _fresh(response, repository=record)

    @app.get(BROWSE_PATHS[4])
    async def browse_knowledge(
        response: Response,
        app_slug: Annotated[str, Query(min_length=1)],
        knowledge_type: str | None = None,
        status: Literal["approved", "proposed", "deprecated", "superseded", "all"] = "approved",
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        if knowledge_type is not None and knowledge_type not in KNOWLEDGE_TYPES:
            raise HTTPException(status_code=422, detail="Unknown knowledge type")
        statuses = ALL_STATUSES if status == "all" else (status,)
        async with get_session_factory()() as session:
            if await AppRepository(session).get_app(app_slug) is None:
                raise HTTPException(status_code=404, detail="App not found")
            chunks = await KnowledgeRepository(session).list_knowledge(
                app_slug=app_slug,
                knowledge_type=knowledge_type,
                active_only=False,
                statuses=statuses,
                limit=limit,
                offset=offset,
            )
        return _fresh(response, chunks=chunks, limit=limit, offset=offset)
