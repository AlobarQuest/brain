from src.brains.open.models import Thought
from src.brains.open.tools.thoughts import enrich_thought, register_thought_tools
from src.core.records import RecordType, ToolTarget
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
    )
}
tool_targets = {"capture_thought": ToolTarget("thought")}


def register(mcp) -> None:
    register_thought_tools(mcp)
    # No register_governance_tools call (Sub-B): thoughts have no in-place approve/
    # reject/deprecate gate — every thought lands pre-approved; promotion into a
    # knowledge brain is WS-6.2, out of scope here.
