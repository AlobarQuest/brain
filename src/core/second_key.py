"""Use of the second main key, kept in memory for the life of the process.

The second key exists only while a main key is being replaced. Seeing it used tells the
replacement tool that a consumer still holds the old key. The app runs as one uvicorn
process, so memory is enough; a redeploy resets it, and the report's ``since`` says so.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime

logger = logging.getLogger(__name__)

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_AGENT_MAX = 80
_PATH_MAX = 200


def _clean(value: str, limit: int) -> str:
    return _CONTROL.sub("", value)[:limit]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class SecondKeyUse:
    """One per app. ``configured`` is whether a second key is in force."""

    def __init__(self, configured: bool) -> None:
        self._configured = configured
        self._since = _now()
        self._last_used: str | None = None

    def note(self, path: str, user_agent: str) -> None:
        """Record one request made with the second key. Logs the path and the user
        agent only, at WARNING because nothing configures logging and INFO is dropped.
        The query string can hold the key, so it is never passed in."""
        self._last_used = _now()
        logger.warning(
            "second main key used: path=%s user_agent=%s",
            _clean(path, _PATH_MAX),
            _clean(user_agent, _AGENT_MAX),
        )

    def report(self) -> dict[str, str | bool | None]:
        return {
            "configured": self._configured,
            "since": self._since,
            "last_used": self._last_used,
        }
