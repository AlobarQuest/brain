"""A second main key: accepted wherever the main key is, off by default, and watched.

The key exists only while a main key is being replaced. Every test here is about one of
three promises: it works like the main key, it is inert when unset, and its use is
recorded without ever writing a key anywhere.
"""

import logging
from datetime import datetime

import httpx
import pytest
from pydantic import ValidationError

from src.core import governance as g
from src.core.config import Settings
from src.core.registry import Capabilities
from src.core.second_key import SecondKeyUse

MAIN = "a" * 64
CONTRIBUTOR = "b" * 64
READ = "c" * 64
SECOND = "d" * 64

BASE = dict(
    brain_type="infra",
    mcp_access_key=MAIN,
    postgres_host="db",
    postgres_user="u",
    postgres_password="p",
    postgres_db="d",
)


class _StubBrain:
    capabilities = Capabilities()

    def register(self, mcp) -> None:
        pass

    def register_routes(self, app) -> None:
        from src.core.proposed import register_proposed_route

        register_proposed_route(app, {})


def _env(monkeypatch, second):
    monkeypatch.setenv("BRAIN_TYPE", "infra")
    monkeypatch.setenv("MCP_ACCESS_KEY", MAIN)
    monkeypatch.setenv("CONTRIBUTOR_KEY", CONTRIBUTOR)
    monkeypatch.setenv("READ_KEY", READ)
    if second is not None:
        monkeypatch.setenv("MCP_ACCESS_KEY_SECOND", second)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("POSTGRES_HOST", "localhost")
    monkeypatch.setenv("POSTGRES_USER", "u")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p")
    monkeypatch.setenv("POSTGRES_DB", "d")


@pytest.fixture
def make_client(monkeypatch):
    """Build the app with the given MCP_ACCESS_KEY_SECOND; returns (client, app)."""
    from src.core.app import create_app
    from src.core.config import get_settings

    def build(second):
        _env(monkeypatch, second)
        get_settings.cache_clear()
        app = create_app(brain=_StubBrain())
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        return client, app

    yield build


# --- settings ---------------------------------------------------------------
def test_second_key_unset_by_default():
    s = Settings(**BASE)
    assert s.mcp_access_key_second is None
    assert s.main_keys() == (MAIN,)


@pytest.mark.parametrize("value", ["", "off", "OFF", " off "])
def test_empty_and_off_disable_the_second_key(value):
    s = Settings(**BASE, mcp_access_key_second=value)
    assert s.mcp_access_key_second is None
    assert s.main_keys() == (MAIN,)


def test_second_key_listed_after_the_main_key():
    s = Settings(**BASE, mcp_access_key_second=SECOND)
    assert s.main_keys() == (MAIN, SECOND)


def test_second_key_equal_to_main_has_no_effect():
    s = Settings(**BASE, mcp_access_key_second=MAIN)
    assert s.main_keys() == (MAIN,)


@pytest.mark.parametrize("other", ["contributor_key", "read_key"])
def test_second_key_equal_to_a_lower_key_is_refused_without_showing_it(other):
    key = "9f3c1e7a5b2d4086" * 4
    with pytest.raises(ValidationError) as excinfo:
        Settings(**BASE, mcp_access_key_second=key, **{other: key})
    _assert_no_slice_of(key, excinfo.value)


def test_malformed_second_key_is_refused_without_showing_it():
    key = "Z3c1e7a5b2d4086f" * 3  # wrong length, wrong alphabet
    with pytest.raises(ValidationError) as excinfo:
        Settings(**BASE, mcp_access_key_second=key)
    assert "mcp_access_key_second" in str(excinfo.value)
    _assert_no_slice_of(key, excinfo.value)


def _assert_no_slice_of(key, error):
    shown = str(error) + repr(error)
    for i in range(len(key) - 7):
        assert key[i : i + 8] not in shown


# --- approver_ok ------------------------------------------------------------
def test_approver_ok_accepts_any_listed_key():
    assert g.approver_ok(MAIN, (MAIN, SECOND)) is True
    assert g.approver_ok(SECOND, (MAIN, SECOND)) is True
    assert g.approver_ok("e" * 64, (MAIN, SECOND)) is False
    assert g.approver_ok(None, (MAIN, SECOND)) is False
    assert g.approver_ok("", (MAIN,)) is False


def test_approver_ok_with_a_non_ascii_header_is_false_not_an_error():
    assert g.approver_ok("é" * 64, (MAIN, SECOND)) is False


def test_require_approver_accepts_the_second_key(monkeypatch):
    _env(monkeypatch, SECOND)
    monkeypatch.setattr(g, "presented_key", lambda: SECOND)
    assert g.require_approver() is True


def test_require_approver_refuses_the_second_key_when_off(monkeypatch):
    _env(monkeypatch, "off")
    monkeypatch.setattr(g, "presented_key", lambda: SECOND)
    assert g.require_approver() is False


# --- the app ----------------------------------------------------------------
async def test_both_keys_pass_sign_in_and_the_approver_route(make_client):
    client, _ = make_client(SECOND)
    for key in (MAIN, SECOND):
        assert (await client.get("/api/proposed", headers={"x-brain-key": key})).status_code == 200
    assert (await client.get("/api/proposed", headers={"x-brain-key": "e" * 64})).status_code == 401


@pytest.mark.parametrize("second", [None, "", "off", MAIN])
async def test_inert_when_unset_off_or_equal_to_main(make_client, second):
    client, _ = make_client(second)
    assert (await client.get("/api/proposed", headers={"x-brain-key": SECOND})).status_code == 401
    assert (await client.get("/api/proposed", headers={"x-brain-key": MAIN})).status_code == 200
    report = (await client.get("/api/second-key", headers={"x-brain-key": MAIN})).json()
    assert report["configured"] is False
    assert report["last_used"] is None


async def test_report_is_for_the_main_keys_only(make_client):
    client, _ = make_client(SECOND)
    for key in (MAIN, SECOND):
        resp = await client.get("/api/second-key", headers={"x-brain-key": key})
        assert resp.status_code == 200
        assert resp.json()["configured"] is True
    contributor = await client.get("/api/second-key", headers={"x-brain-key": CONTRIBUTOR})
    assert (contributor.status_code, contributor.json()) == (403, {"error": "not_authorized"})
    assert (await client.get("/api/second-key", headers={"x-brain-key": READ})).status_code == 401
    assert (await client.get("/api/second-key")).status_code == 401


async def test_second_key_use_is_recorded_and_logged_once(make_client, caplog):
    client, app = make_client(SECOND)
    caplog.set_level(logging.DEBUG, logger="src.core.second_key")
    agent = "x" * 200
    resp = await client.get(f"/api/proposed?key={SECOND}&other=1", headers={"user-agent": agent})
    assert resp.status_code == 200
    records = [r for r in caplog.records if r.name == "src.core.second_key"]
    assert len(records) == 1
    line = records[0].getMessage()
    assert "/api/proposed" in line
    assert "x" * 80 in line and "x" * 81 not in line
    assert SECOND not in caplog.text and "other=1" not in caplog.text
    report = app.state.second_key_use.report()
    assert report["last_used"] is not None
    datetime.fromisoformat(report["last_used"])


async def test_main_key_use_sets_nothing(make_client, caplog):
    client, app = make_client(SECOND)
    caplog.set_level(logging.DEBUG, logger="src.core.second_key")
    await client.get("/api/proposed", headers={"x-brain-key": MAIN})
    assert app.state.second_key_use.report()["last_used"] is None
    assert not [r for r in caplog.records if r.name == "src.core.second_key"]


async def test_asking_about_the_second_key_with_it_sets_nothing(make_client, caplog):
    client, app = make_client(SECOND)
    caplog.set_level(logging.DEBUG, logger="src.core.second_key")
    resp = await client.get("/api/second-key", headers={"x-brain-key": SECOND})
    assert resp.json()["last_used"] is None
    assert app.state.second_key_use.report()["last_used"] is None
    assert not [r for r in caplog.records if r.name == "src.core.second_key"]


# --- SecondKeyUse -----------------------------------------------------------
def test_report_shape_before_any_use():
    use = SecondKeyUse(configured=True)
    report = use.report()
    assert report["configured"] is True
    assert report["last_used"] is None
    since = datetime.fromisoformat(report["since"])
    assert since.utcoffset().total_seconds() == 0


def test_note_strips_control_characters_and_cuts_the_agent(caplog):
    caplog.set_level(logging.DEBUG, logger="src.core.second_key")
    use = SecondKeyUse(configured=True)
    use.note("/p\nath", "ag\r\nent\x00\x1b[31m" + "y" * 200)
    assert len(caplog.records) == 1
    line = caplog.records[0].getMessage()
    assert "\n" not in line and "\r" not in line and "\x00" not in line and "\x1b" not in line
    assert "agent[31m" + "y" * 71 in line and "y" * 72 not in line


def test_note_counts_the_cut_after_control_characters_are_removed(caplog):
    caplog.set_level(logging.DEBUG, logger="src.core.second_key")
    use = SecondKeyUse(configured=True)
    use.note("/p", "\n".join("z" * 10 for _ in range(20)))  # 200 z plus 19 newlines
    line = caplog.records[0].getMessage()
    assert "z" * 80 in line and "z" * 81 not in line


def test_the_use_line_is_at_warning_or_higher(caplog):
    """Nothing configures logging, so the root logger drops anything below WARNING."""
    caplog.set_level(logging.DEBUG, logger="src.core.second_key")
    SecondKeyUse(configured=True).note("/p", "agent")
    assert caplog.records[0].levelno >= logging.WARNING


async def test_trailing_slash_on_the_report_path_is_not_a_use(make_client):
    client, app = make_client(SECOND)
    await client.get("/api/second-key/", headers={"x-brain-key": SECOND})
    assert app.state.second_key_use.report()["last_used"] is None
