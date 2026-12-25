"""Edit, delete, history, restore, and erase on the admin screen, against Postgres."""

import re
from html import unescape

import httpx
import pytest

from src.core import address_guard
from src.core import record_store as store
from src.core.address_guard import AddressBook
from src.core.admin import audit, forms
from src.core.admin.app import create_admin_app
from src.core.changes import Changes
from tests.pg import samples
from tests.pg.samples import EVERY_TYPE, SAMPLES, reload, service, versions


@pytest.fixture
async def screen(pg_brain):
    """Returns ``open(brain name) -> (brain module, client)``."""
    clients = []

    def use(name: str):
        brain = pg_brain(name)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_admin_app(brain)),
            base_url="http://admin:8101",
            headers={"origin": "http://admin:8101"},
            follow_redirects=True,
        )
        clients.append(client)
        return brain, client

    yield use
    for client in clients:
        await client.aclose()


def typed(page: str) -> dict[str, str]:
    """What a browser would post for the page's edit form, CRLF line ends included."""
    areas = re.findall(r'<textarea id="[^"]*" name="([^"]*)"[^>]*>\n(.*?)</textarea>', page, re.S)
    base = re.findall(r'name="_base" value="(\d+)"', page)
    return {k: unescape(v).replace("\n", "\r\n") for k, v in areas} | {"_base": base[0]}


def hidden(page: str) -> dict[str, str]:
    """What the page's own button posts."""
    return dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', page))


async def log() -> list[tuple]:
    rows, _ = await store.list_records(audit.RECORD)
    return [(r.tool, r.record_type, r.record_id, r.outcome) for r in reversed(rows)]


@EVERY_TYPE
async def test_edit_every_type(screen, name, record_type):
    brain, client = screen(name)
    row = await SAMPLES[name, record_type].make()
    url = f"/records/{record_type}/{row.id}/edit"
    form = typed((await client.get(url)).text)
    record = brain.records[record_type]
    assert set(form) == {*record.editable, "_base"}

    unchanged = await client.post(url, data=form)
    assert "Nothing changed" in unchanged.text
    assert (await versions(), await log()) == ([], [])

    change = SAMPLES[name, record_type].fields
    shown = {
        f.name: forms.shown(f, change[f.name])
        for f in forms.edit_fields(record)
        if f.name in change
    }
    saved = await client.post(url, data=form | shown)
    assert "Saved:" in saved.text, saved.text
    now = await reload(row)
    assert {k: getattr(now, k) for k in change} == change
    assert [v.actor for v in await versions()] == ["admin screen"]
    assert await log() == [("update", record_type, str(row.id), "ok")]


async def test_only_changed_fields_are_sent_and_blank_clears(screen):
    _, client = screen("infra")
    row = await SAMPLES["infra", "rule"].make()
    url = f"/records/rule/{row.id}/edit"
    form = typed((await client.get(url)).text)
    await client.post(url, data=form | {"check": ""})
    assert (await reload(row)).check is None
    rows, _ = await store.list_records(audit.RECORD)
    assert rows[0].arguments["fields"] == {"check": None}


@pytest.mark.parametrize(
    ("change", "problem"),
    [({"check": "{"}, "not valid JSON"), ({"rule": " "}, "required"), ({"severity": "X"}, "inval")],
)
async def test_bad_value_keeps_what_was_typed(screen, change, problem):
    _, client = screen("infra")
    row = await SAMPLES["infra", "rule"].make()
    url = f"/records/rule/{row.id}/edit"
    form = typed((await client.get(url)).text) | {"reason": "typed text"} | change
    page = await client.post(url, data=form)
    assert page.status_code == 422
    assert problem in page.text and "typed text" in page.text
    assert (await reload(row)).reason == "r"


async def test_edit_stops_when_the_record_changed_meanwhile(screen):
    brain, client = screen("infra")
    row = await SAMPLES["infra", "lesson"].make()
    url = f"/records/lesson/{row.id}/edit"
    form = typed((await client.get(url)).text) | {"title": "mine"}
    await service(brain).update("lesson", row.id, {"content": "an agent's"})
    page = await client.post(url, data=form)
    assert page.status_code == 422
    assert "title, content" in page.text
    assert (await reload(row)).content == "an agent's"
    await client.post(url, data=typed(page.text))
    assert ((await reload(row)).title, (await reload(row)).content) == ("mine", "c")


async def test_delete_confirms_then_restores(screen):
    _, client = screen("app")
    row = await samples.chunk()
    form = {"record_type": "app", "id": "app-a", "_from": "record"}
    page = (await client.post("/tools/delete", data=form)).text
    assert "This also removes 1 app_knowledge" in page
    assert await versions() == []
    done = await client.post("/tools/delete", data=hidden(page))
    assert done.url.path == "/deleted/app" and "App" in done.text
    app_id = str(row.app_id)
    back = await client.post(
        "/tools/restore", data={"record_type": "app", "id": app_id, "_from": "record"}
    )
    assert back.url.path == f"/records/app/{app_id}"
    assert (await reload(row)).content == "old text"
    assert [entry[0] for entry in await log()] == ["delete", "restore"]
    rows, _ = await store.list_records(audit.RECORD)
    assert (rows[1].before["id"], rows[1].before["name"]) == (app_id, "App")


async def test_delete_in_use_offers_no_confirm(screen):
    _, client = screen("code")
    await SAMPLES["code", "rule"].make()
    page = (await client.post("/tools/delete", data={"record_type": "road", "id": "road-a"})).text
    assert "still in use" in page and "Confirm delete</button>" not in page


async def test_history_shows_what_changed_and_restores(screen):
    brain, client = screen("infra")
    row = await SAMPLES["infra", "lesson"].make()
    changed = await service(brain).update("lesson", row.id, {"content": "second"})
    page = (await client.get(f"/records/lesson/{row.id}/history")).text
    assert re.findall(r'<th scope="row">(\w+)</th>', page) == ["content"]
    form = {"record_type": "lesson", "id": str(row.id), "version": changed["replaced_version"]}
    await client.post("/tools/restore", data=form | {"_from": "record"})
    assert (await reload(row)).content == "c"


async def test_pending_change_shows_full_text_and_can_be_acknowledged(screen):
    brain, client = screen("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain)
    waiting = await Changes(records).propose_update("lesson", row.id, {"content": "x" * 900})
    page = (await client.get("/pending")).text
    assert "x" * 900 in page and "acknowledge_conflict" not in page
    await records.update("lesson", row.id, {"content": "meanwhile"})
    page = (await client.get("/pending")).text
    assert "The record changed after this was proposed" in page
    form = {"record_type": "change", "id": str(waiting["change_id"]), "_from": "pending"}
    done = await client.post("/tools/approve", data=form | {"acknowledge_conflict": "true"})
    assert done.url.path == "/pending"
    assert (await reload(row)).content == "x" * 900


@pytest.mark.parametrize("deleted_first", [True, False])
async def test_erase_confirms_and_leaves_an_empty_log_entry(screen, deleted_first):
    brain, client = screen("open")
    row = await samples.thought("private")
    if deleted_first:
        await service(brain).delete("thought", str(row.id))
    form = {"record_type": "thought", "id": str(row.id), "_from": "record"}
    page = (await client.post("/tools/erase", data=form)).text
    assert "undo this" in page and "private" in page
    await client.post("/tools/erase", data=form | {"_confirm": "yes"})
    assert await versions() == []
    rows, _ = await store.list_records(audit.RECORD)
    (entry,) = rows
    assert (entry.tool, entry.record_id, entry.before, entry.arguments) == (
        "erase",
        str(row.id),
        None,
        {},
    )
    missing = await client.post("/tools/erase", data=form)
    assert "nothing was run" in missing.text


@pytest.mark.parametrize("path", ["/records/admin_log/1/edit", "/deleted/admin_log", "/deleted/x"])
async def test_log_cannot_be_changed(screen, path):
    _, client = screen("infra")
    assert (await client.get(path)).status_code == 404


async def test_restore_offers_a_way_past_a_retired_address(screen, monkeypatch):
    brain, client = screen("code")
    row = await SAMPLES["code", "lesson"].make()
    records = service(brain)
    await records.update("lesson", row.id, {"content": "ran on 203.0.113.9"})
    await records.delete("lesson", row.id)
    book = AddressBook(current={}, retired={"203.0.113.9": "prod-x"})
    monkeypatch.setattr(address_guard, "_cache", (float("inf"), book))
    form = {"record_type": "lesson", "id": str(row.id), "_from": "record"}
    page = await client.post("/tools/restore", data=form)
    assert "Restore anyway" in page.text
    done = await client.post("/tools/restore", data=hidden(page.text))
    assert done.url.path == f"/records/lesson/{row.id}"
