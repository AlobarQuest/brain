from datetime import UTC, datetime

from fastmcp import FastMCP
from sqlalchemy.ext.asyncio import AsyncSession

from src.brains.app.models import LANDING_UNKNOWN, LANDING_VALUES, App, Repository
from src.brains.app.repositories.apps import AppRepository, canonical_repo_slug
from src.brains.app.repositories.knowledge import KnowledgeRepository
from src.brains.app.services.classifier import KNOWLEDGE_TYPES
from src.core.address_guard import fetch_address_book, hint_only, refusal, scan
from src.core.db import get_session_factory
from src.core.governance import require_approver
from src.core.records import RecordError

APP_STATUSES = ["active", "archived", "in-progress", "paused"]


def serialize_app_profile(app, coverage: dict, landing: dict | None = None) -> dict:
    """Build the get_app response. This dict IS the public contract consumed by
    downstream agents (e.g. the infraops brief generator); keep it stable and
    additive. `github_repo` is "owner/repo" or null; `environments` is a list of
    {name, branch, url, coolify_app_uuid} records (branch/url null when unknown).

    `landing` is this app's REPOSITORY's determination, or None. The three
    default_branch_landing keys keep their names and meanings, but the fact is a
    property of the repository the app deploys from, so an app with no
    `github_repo` — nowhere for a commit to land — reports `unknown`. That is
    weaker than the `inert` such apps held under WS-P2.29 and it is the honest
    answer: a question about a repository that does not exist has no answer, and
    `github_repo` being null already records why."""
    landing = landing or {}
    return {
        "slug": app.slug,
        "name": app.name,
        "description": app.description,
        "tech_stack": app.tech_stack,
        "repo_path": app.repo_path,
        "deployment_url": app.deployment_url,
        "github_repo": app.github_repo,
        "environments": app.environments,
        # Projected to the string 'unknown', never served as null. A falsy value
        # invites `if not landing: proceed`, which reads "nobody looked" as
        # permission — the exact inference this record exists to remove. The REST
        # route makes the same projection; the two surfaces must agree.
        "default_branch_landing": landing.get("landing") or LANDING_UNKNOWN,
        "default_branch_landing_determined_at": landing.get("determined_at"),
        "default_branch_landing_evidence": landing.get("evidence"),
        "status": app.status,
        "tags": app.tags,
        "onboarding_status": app.onboarding_status,
        "last_onboarded_at": app.last_onboarded_at.isoformat() if app.last_onboarded_at else None,
        "created_at": app.created_at.isoformat() if app.created_at else None,
        "coverage": coverage,
    }


def _invalid_environments(environments: list | None) -> str | None:
    """An `invalid_params` error unless each entry is an object whose `url` is a string or null."""
    for index, env in enumerate(environments or []):
        if not isinstance(env, dict):
            return f"invalid_params: environments[{index}] must be an object"
        if not isinstance(env.get("url"), str | None):
            return f"invalid_params: environments[{index}].url must be a string or null"
    return None


def invalid_app_fields(fields: dict) -> str | None:
    """The first `invalid_params` error in the fields an update would set, or None."""
    if "status" in fields and fields["status"] not in APP_STATUSES:
        return f"invalid_params: status must be one of {', '.join(APP_STATUSES)}"
    # Refuse a shape the landing fold cannot match. An app stored as
    # "https://github.com/O/r" is invisible to a query for "O/r", and an
    # invisible app cannot make the answer 'unknown' — it silently is not
    # counted, turning a repository that redeploys into one reading 'inert'.
    github_repo = fields.get("github_repo")
    if github_repo is not None and canonical_repo_slug(github_repo) is None:
        return "invalid_params: github_repo must be 'owner/repo'"
    return _invalid_environments(fields.get("environments"))


async def prepare_app(session: AsyncSession, row: App, changed: dict) -> dict:
    if (bad := invalid_app_fields(changed)) is not None:
        raise RecordError(bad)
    if "slug" in changed:
        chunks = sum((await KnowledgeRepository(session).count_by_type(row.slug)).values())
        if chunks:
            raise RecordError("in_use", fields=["slug"], hint=f"{chunks} knowledge chunks use it")
    if changed.get("github_repo"):
        await AppRepository(session).ensure_repository(changed["github_repo"])
    return {}


async def prepare_repository(_session: AsyncSession, row: Repository, changed: dict) -> dict:
    """The value, its evidence, and its date are one claim, stamped here (see
    ``record_default_branch_landing``). ``unknown`` or an empty value withdraws it."""
    landing = changed.get("default_branch_landing", row.default_branch_landing)
    if landing in (None, LANDING_UNKNOWN):
        return {
            "default_branch_landing": None,
            "default_branch_landing_evidence": None,
            "default_branch_landing_determined_at": None,
        }
    if landing not in LANDING_VALUES:
        allowed = [*LANDING_VALUES, LANDING_UNKNOWN]
        raise RecordError("invalid_value", fields=["default_branch_landing"], allowed=allowed)
    evidence = changed.get("default_branch_landing_evidence", row.default_branch_landing_evidence)
    if not evidence or not evidence.strip():
        raise RecordError("invalid_value", fields=["default_branch_landing_evidence"])
    return {"default_branch_landing_determined_at": datetime.now(UTC)}


def register_app_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def list_apps(
        status: str | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        """List all registered apps with optional filters by status or tags."""
        async with get_session_factory()() as session:
            repo = AppRepository(session)
            apps = await repo.list_apps(status=status, tags=tags)
        return {"apps": apps}

    @mcp.tool()
    async def get_app(slug: str) -> dict:
        """Get full profile and knowledge coverage for one app. Call before asking the user questions the brain might already answer."""
        async with get_session_factory()() as session:
            app_repo = AppRepository(session)
            app = await app_repo.get_app(slug)
            if not app:
                return {"error": "not_found"}

            knowledge_repo = KnowledgeRepository(session)
            type_counts = await knowledge_repo.count_by_type(slug)
            landing = (
                await app_repo.resolve_default_branch_landing(app.github_repo)
                if app.github_repo
                else None
            )

        coverage = {t: type_counts.get(t, 0) for t in KNOWLEDGE_TYPES}

        return serialize_app_profile(app, coverage, landing)

    @mcp.tool()
    async def update_app(
        slug: str,
        name: str | None = None,
        description: str | None = None,
        tech_stack: dict | None = None,
        status: str | None = None,
        deployment_url: str | None = None,
        tags: list[str] | None = None,
        repo_path: str | None = None,
        github_repo: str | None = None,
        environments: list[dict] | None = None,
        allow_retired: bool = False,
    ) -> dict:
        """Update structured fields on an app (name, description, tech_stack, status, tags, repo_path, deployment_url, github_repo, environments).

        environments is a list of {name, branch, url, coolify_app_uuid} records describing,
        per environment, the git branch each one deploys from.

        APPROVER KEY ONLY: the app record is approved state with no proposal path,
        so a contributor key could otherwise rewrite it without review.

        A retired host address in description, deployment_url or an environment url is refused
        unless allow_retired=True (for dated history).
        """
        if not require_approver():
            return {"error": "not_authorized", "hint": "updating an app requires the approver key"}
        all_fields = {
            "name": name,
            "description": description,
            "tech_stack": tech_stack,
            "status": status,
            "deployment_url": deployment_url,
            "tags": tags,
            "repo_path": repo_path,
            "github_repo": github_repo,
            "environments": environments,
        }
        fields = {k: v for k, v in all_fields.items() if v is not None}
        if not fields:
            return {"error": "invalid_params: no updatable fields provided"}
        if (bad := invalid_app_fields(fields)) is not None:
            return {"error": bad}

        # Fetched before the session opens so the HTTP call is not held inside a transaction.
        hits = scan(
            [description, deployment_url, *(env.get("url") for env in environments or [])],
            await fetch_address_book(),
        )
        if hits.any_retired and not allow_retired:
            return refusal(hits)

        async with get_session_factory()() as session:
            repo = AppRepository(session)
            app = await repo.update_app(slug, **fields)
            if not app:
                return {"error": "not_found"}
            if "github_repo" in fields:
                # Declaring the repository registers it, unassessed. Without
                # this, an app the estate knows perfectly well would answer
                # `no_app_record` — "we have never heard of this repository" —
                # when the truth is "we know it and nobody has assessed it".
                await repo.ensure_repository(fields["github_repo"])
            await session.commit()

        return {
            "slug": app.slug,
            "name": app.name,
            "status": app.status,
            "updated": list(fields.keys()),
            **hint_only(hits),
        }

    @mcp.tool()
    async def list_repositories() -> dict:
        """List every repository the estate reasons about, with its
        default-branch landing.

        A repository may appear here with NO application: that is a repository
        the factory can target and nothing deploys from — `intent-packages` and
        `project-standards` are the cases this exists for. `list_apps` cannot
        show them, because they are not apps.
        """
        async with get_session_factory()() as session:
            repositories = await AppRepository(session).list_repositories()
        return {"repositories": repositories}

    @mcp.tool()
    async def record_default_branch_landing(github_repo: str, landing: str, evidence: str) -> dict:
        """Record whether landing a commit on this REPOSITORY's default branch
        changes something already running.

        github_repo is "owner/repo". Keyed on the repository, not an app slug,
        because that is what the fact is a property of: one repository can feed
        several running apps (AlobarQuest/brain feeds four) and one answer covers
        all of them, and a repository the factory targets may deploy nothing at
        all and still have an answer. Recording against a repository the registry
        has not seen REGISTERS it — that is how a factory-targetable,
        not-deployed repository enters the registry.

        landing is 'redeploys' (merging advances something already serving, with
        no further human act) or 'inert' (nothing already serving changes until a
        separate act). A repository nobody has assessed holds null, which reads as
        'unknown' and must never be read as 'inert'.

        Passing landing='unknown' RETRACTS a determination, clearing all three
        columns back to null. Without it the fail-closed state would be reachable
        only until someone first wrote, so a determination later found to have
        been read against the wrong repository could be corrected only to a claim
        you cannot support. Retracting takes no evidence, because you are
        withdrawing an assertion rather than making one.

        evidence must name what was read to reach the answer — the workflow file
        and its trigger, the git-provider webhook, or the hosting platform's
        build configuration. Three mechanisms produce 'redeploys' independently
        and no single one of them is sufficient to rule the answer out: a
        workflow step, a repository webhook pointed at the deploy target, and a
        hosting platform's own git integration.

        Deliberately separate from update_app rather than three more of its
        optional fields: the value, its determination date and its evidence are
        one indivisible claim, and a DB CHECK refuses any row that carries the
        value without the other two. The date is stamped here, server-side, so a
        determination cannot be back-dated by its author.

        APPROVER KEY ONLY: the factory's landing lane merges an 'inert' repository
        without a deploy policy, so writing this fact is an approval act.
        """
        if not require_approver():
            return {
                "error": "not_authorized",
                "hint": "recording a landing determination requires the approver key",
            }
        retracting = landing == LANDING_UNKNOWN
        if not retracting:
            if landing not in LANDING_VALUES:
                allowed = ", ".join((*LANDING_VALUES, LANDING_UNKNOWN))
                return {"error": f"invalid_params: landing must be one of {allowed}"}
            if not evidence or not evidence.strip():
                return {"error": "invalid_params: evidence is required (what did you read?)"}
        # A reference the fold cannot match would be stored under a key nobody
        # will ever ask for, while the key they do ask returns no_app_record.
        if canonical_repo_slug(github_repo) is None:
            return {"error": "invalid_params: github_repo must be 'owner/repo'"}

        determined_at = None if retracting else datetime.now(UTC)
        async with get_session_factory()() as session:
            repo = AppRepository(session)
            repository = await repo.record_repository_landing(
                github_repo,
                None if retracting else landing,
                None if retracting else evidence.strip(),
                determined_at,
            )
            if not repository:
                return {"error": "invalid_params: github_repo must be 'owner/repo'"}
            canonical_slug = repository.canonical_slug
            await session.commit()

        return {
            "github_repo": github_repo,
            "canonical_slug": canonical_slug,
            "default_branch_landing": LANDING_UNKNOWN if retracting else landing,
            "determined_at": determined_at.isoformat() if determined_at else None,
        }
