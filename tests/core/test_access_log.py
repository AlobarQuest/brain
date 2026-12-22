"""The uvicorn access log must never carry the query string, where a key can sit."""

import io
import logging

import pytest
from uvicorn.config import LOGGING_CONFIG
from uvicorn.logging import AccessFormatter

from src.core.access_log import QueryStringFilter, install_query_string_filter
from src.core.app import create_app
from src.core.config import get_settings
from src.core.registry import Capabilities

KEY = "0123456789abcdef" * 4
UVICORN_FORMAT = '%s - "%s %s HTTP/%s" %d'
ACCESS = logging.getLogger("uvicorn.access")


class StubBrain:
    capabilities = Capabilities()

    def register(self, mcp) -> None:
        pass


def _record(args: object) -> logging.LogRecord:
    return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, UVICORN_FORMAT, args, None)


def _uvicorn_args(target: str) -> tuple:
    return ("10.0.0.7:5555", "POST", target, "1.1", 200)


def test_query_string_is_removed_from_the_target() -> None:
    record = _record(_uvicorn_args(f"/mcp?key={KEY}"))

    assert QueryStringFilter().filter(record) is True

    message = record.getMessage()
    assert message == '10.0.0.7:5555 - "POST /mcp HTTP/1.1" 200'
    assert not any(KEY[i : i + 8] in message for i in range(len(KEY) - 7))


def test_fragment_is_removed_too() -> None:
    record = _record(_uvicorn_args("/mcp#frag"))

    assert QueryStringFilter().filter(record) is True
    assert record.getMessage() == '10.0.0.7:5555 - "POST /mcp HTTP/1.1" 200'


def test_record_without_a_query_string_is_unchanged() -> None:
    record = _record(_uvicorn_args("/api/health"))

    assert QueryStringFilter().filter(record) is True
    assert record.args == _uvicorn_args("/api/health")


@pytest.mark.parametrize(
    "args", [None, (), ("a", "b"), ("a", "b", "/x?key=1"), "text", ("a", "b", 3, "1.1", 200)]
)
def test_unexpected_shape_is_dropped(args: object) -> None:
    assert QueryStringFilter().filter(_record(args)) is False


def _remove_filters() -> None:
    ACCESS.filters = [f for f in ACCESS.filters if not isinstance(f, QueryStringFilter)]


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("BRAIN_TYPE", "infra")
    monkeypatch.setenv("MCP_ACCESS_KEY", KEY)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("POSTGRES_HOST", "localhost")
    monkeypatch.setenv("POSTGRES_USER", "u")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p")
    monkeypatch.setenv("POSTGRES_DB", "d")
    get_settings.cache_clear()
    _remove_filters()
    yield
    get_settings.cache_clear()
    _remove_filters()


def test_create_app_installs_the_filter_once(env) -> None:
    assert not any(isinstance(f, QueryStringFilter) for f in ACCESS.filters)

    create_app(brain=StubBrain())
    create_app(brain=StubBrain())

    assert sum(isinstance(f, QueryStringFilter) for f in ACCESS.filters) == 1


def test_uvicorn_access_logger_output_carries_no_key(env) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        AccessFormatter(LOGGING_CONFIG["formatters"]["access"]["fmt"], use_colors=False)
    )
    install_query_string_filter()
    ACCESS.addHandler(handler)
    previous_level = ACCESS.level
    ACCESS.setLevel(logging.INFO)
    try:
        # The call h11_impl and httptools_impl make; UVICORN_FORMAT is copied from them.
        ACCESS.info(UVICORN_FORMAT, *_uvicorn_args(f"/mcp?key={KEY}"))
    finally:
        ACCESS.removeHandler(handler)
        ACCESS.setLevel(previous_level)

    output = stream.getvalue()
    assert "/mcp" in output
    assert not any(KEY[i : i + 8] in output for i in range(len(KEY) - 7))
