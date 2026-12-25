import asyncio
import json
import re

import httpx
from fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field

from src.brains.open.models import Thought
from src.brains.open.repositories.thoughts import ThoughtRepository
from src.core.config import get_settings
from src.core.db import get_session_factory
from src.core.embeddings import get_embeddings_client
from src.core.records import RecordError

OPENROUTER_BASE = "https://openrouter.ai/api/v1"

METADATA_SYSTEM_PROMPT = """Extract metadata from the user's captured thought. Return JSON with:
- "people": array of people mentioned (empty if none)
- "action_items": array of implied to-dos (empty if none)
- "dates_mentioned": array of dates YYYY-MM-DD (empty if none)
- "topics": array of 1-3 short topic tags (always at least one)
- "type": one of "observation", "task", "idea", "reference", "person_note"
Only extract what's explicitly there."""
THOUGHT_TYPES = frozenset({"observation", "task", "idea", "reference", "person_note"})
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_METADATA = {
    "people": [],
    "action_items": [],
    "dates_mentioned": [],
    "topics": ["uncategorized"],
    "type": "observation",
}


def _normalize_metadata(value: object) -> dict:
    if not isinstance(value, dict) or value.get("type") not in THOUGHT_TYPES:
        return dict(DEFAULT_METADATA)
    normalized: dict = {"type": value["type"]}
    for key, minimum, maximum in (
        ("people", 0, 50),
        ("action_items", 0, 50),
        ("dates_mentioned", 0, 50),
        ("topics", 1, 3),
    ):
        items = value.get(key)
        if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
            return dict(DEFAULT_METADATA)
        cleaned = [item.strip() for item in items if item.strip()]
        if len(cleaned) < minimum:
            return dict(DEFAULT_METADATA)
        if key == "dates_mentioned" and any(not DATE_RE.fullmatch(item) for item in cleaned):
            return dict(DEFAULT_METADATA)
        normalized[key] = cleaned[:maximum]
    return normalized


async def _extract_metadata(text: str) -> dict:
    """Extract structured metadata from a thought via OpenRouter chat completion."""
    settings = get_settings()
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(
            f"{OPENROUTER_BASE}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.openrouter_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "openai/gpt-4o-mini",
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": METADATA_SYSTEM_PROMPT},
                    {"role": "user", "content": text},
                ],
            },
        )
        if not r.is_success:
            msg = r.text
            raise RuntimeError(f"OpenRouter request failed: {r.status_code} {msg}")
        data = r.json()
    try:
        return _normalize_metadata(json.loads(data["choices"][0]["message"]["content"]))
    except json.JSONDecodeError, KeyError, IndexError, TypeError:
        return dict(DEFAULT_METADATA)


async def enrich_thought(changed: dict) -> dict:
    """The embedding and metadata of a thought's new text."""
    client = get_embeddings_client(get_settings())
    if client is None:
        raise RecordError("embedding_unavailable", hint="openrouter_api_key is not set")
    embedding, metadata = await asyncio.gather(
        client.embed(changed["content"]), _extract_metadata(changed["content"])
    )
    return {"embedding": embedding, "metadata_": metadata | {"source": "mcp"}}


async def _save_thought(content: str) -> tuple[Thought, str]:
    """Embed and store a thought. Returns it, and the line that tells the caller what it held."""
    settings = get_settings()
    client = get_embeddings_client(settings)
    if client is None:
        raise RuntimeError("openrouter_api_key is required for the open brain")

    embedding, metadata = await asyncio.gather(
        client.embed(content),
        _extract_metadata(content),
    )
    metadata["source"] = "mcp"

    async with get_session_factory()() as session:
        repo = ThoughtRepository(session)
        # Sub-B: open thoughts are approved/informational observations; in-place
        # approval/promotion is WS-6.2. No find_conflicts call — thoughts are
        # excluded from conflict detection.
        thought = await repo.create(
            content=content,
            embedding=embedding,
            metadata=metadata,
        )
        await session.commit()

    confirmation = f"Captured as {metadata.get('type', 'thought')}"
    if topics := metadata.get("topics"):
        confirmation += f" — {', '.join(topics)}"
    if people := metadata.get("people"):
        confirmation += f" | People: {', '.join(people)}"
    if actions := metadata.get("action_items"):
        confirmation += f" | Actions: {'; '.join(actions)}"
    return thought, confirmation


class NewThought(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(pattern=r"\S")


async def add_thought(fields: dict) -> dict:
    """``capture_thought``, and also the id, which its own response leaves out."""
    content = NewThought.model_validate(fields).content
    thought, confirmation = await _save_thought(content)
    return {"created": True, "id": str(thought.id), "message": confirmation}


def register_thought_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def capture_thought(content: str) -> dict:
        """Save a new thought to the Open Brain. Generates an embedding and extracts metadata automatically. Use this when the user wants to save something to their brain directly from any AI client — notes, insights, decisions, or migrated content from other systems."""
        _, confirmation = await _save_thought(content)
        return {"message": confirmation}

    @mcp.tool()
    async def search_thoughts(
        query: str,
        limit: int = 10,
        threshold: float = 0.35,
    ) -> dict:
        """Search captured thoughts by meaning. Use this when the user asks about a topic, person, or idea they've previously captured."""
        limit = max(1, min(limit, 50))
        settings = get_settings()
        client = get_embeddings_client(settings)
        if client is None:
            raise RuntimeError("openrouter_api_key is required for the open brain")
        query_embedding = await client.embed(query)

        async with get_session_factory()() as session:
            repo = ThoughtRepository(session)
            results = await repo.search(
                query_embedding=query_embedding,
                threshold=threshold,
                limit=limit,
            )

        if not results:
            return {"message": f'No thoughts found matching "{query}".'}

        formatted = []
        for i, r in enumerate(results):
            m = r["metadata"] or {}
            parts = [
                f"--- Result {i + 1} ({r['similarity'] * 100:.1f}% match) ---",
                f"Captured: {r['created_at'].strftime('%m/%d/%Y') if r['created_at'] else 'unknown'}",
                f"Type: {m.get('type', 'unknown')}",
            ]
            if topics := m.get("topics"):
                parts.append(f"Topics: {', '.join(topics)}")
            if people := m.get("people"):
                parts.append(f"People: {', '.join(people)}")
            if actions := m.get("action_items"):
                parts.append(f"Actions: {'; '.join(actions)}")
            parts.append(f"\n{r['content']}")
            formatted.append("\n".join(parts))

        return {"message": f"Found {len(results)} thought(s):\n\n" + "\n\n".join(formatted)}

    @mcp.tool()
    async def list_thoughts(
        limit: int = 10,
        type: str | None = None,
        topic: str | None = None,
        person: str | None = None,
        days: int | None = None,
    ) -> dict:
        """List recently captured thoughts with optional filters by type, topic, person, or time range. Use this when the user wants to see recent captures or browse by category."""
        limit = max(1, min(limit, 100))
        async with get_session_factory()() as session:
            repo = ThoughtRepository(session)
            thoughts = await repo.list_thoughts(
                limit=limit,
                type_filter=type,
                topic_filter=topic,
                person_filter=person,
                days=days,
            )

        if not thoughts:
            return {"message": "No thoughts found."}

        formatted = []
        for i, t in enumerate(thoughts):
            m = t.metadata_ or {}
            tags = ", ".join(m.get("topics", []))
            line = (
                f"{i + 1}. [{t.created_at.strftime('%m/%d/%Y')}] "
                f"({m.get('type', '??')}{' - ' + tags if tags else ''})\n"
                f"   {t.content}"
            )
            formatted.append(line)

        return {"message": f"{len(thoughts)} recent thought(s):\n\n" + "\n\n".join(formatted)}

    @mcp.tool()
    async def thought_stats() -> dict:
        """Get a summary of all captured thoughts: totals, types, top topics, and people. Use this for an overview of what's stored in the brain."""
        async with get_session_factory()() as session:
            repo = ThoughtRepository(session)
            stats = await repo.stats()

        lines = [
            f"Total thoughts: {stats['total']}",
            f"Date range: {stats['date_range']['earliest'] or 'N/A'} → {stats['date_range']['latest'] or 'N/A'}",
            "",
            "Types:",
        ]
        for t, count in stats["types"].items():
            lines.append(f"  {t}: {count}")

        if stats["topics"]:
            lines.append("\nTop topics:")
            for t, count in stats["topics"].items():
                lines.append(f"  {t}: {count}")

        if stats["people"]:
            lines.append("\nPeople mentioned:")
            for p, count in stats["people"].items():
                lines.append(f"  {p}: {count}")

        return {"message": "\n".join(lines)}
