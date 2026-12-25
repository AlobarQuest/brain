from src.brains.open.models import Thought
from src.brains.open.tools.thoughts import add_thought, enrich_thought, register_thought_tools
from src.core.proposed import proposed_sources, register_proposed_route
from src.core.record_tools import register_record_tools
from src.core.records import Add, RecordType, ToolTarget
from src.core.registry import Capabilities

capabilities = Capabilities(embeddings=True, auth_exact=("/api/health",), auth_prefixes=())

records = {
    # Reads here ignore status, so a deprecated thought would still be served.
    "thought": RecordType(
        Thought,
        lambda r: (r.content.strip().splitlines() or [""])[0],
        lambda r: r.content,
        delete="permanent",
        editable=("content",),
        derived=("embedding", "metadata_"),
        enrich=enrich_thought,
        add=Add(run=add_thought),
    )
}
tool_targets = {"capture_thought": ToolTarget("thought")}


def register(mcp) -> None:
    register_thought_tools(mcp)
    # No deprecate: every thought lands approved, and reads here ignore status. approve and
    # reject decide proposed changes only.
    register_record_tools(mcp, records, deprecate=False)


def register_routes(app) -> None:
    register_proposed_route(app, proposed_sources(records))
