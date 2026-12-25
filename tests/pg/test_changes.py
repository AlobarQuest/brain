"""Updates and deletes that a caller without the approver key proposes."""

import asyncio

import pytest
import sqlalchemy as sa

from src.core.address_guard import AddressBook
from src.core.changes import Changes, PendingChange
from src.core.db import get_session_factory
from src.core.governance import acting_as_approver
from src.core.history import ACTOR_CONTRIBUTOR, RecordHistory, acting_as
from src.core.proposed import CUT_NOTE, SUMMARY_MAX, proposed_sources
from src.core.record_service import RecordService
from tests.pg import samples
from tests.pg.samples import EVERY_TYPE, SAMPLES, reload, service, versions


async def approve(changes: Changes, id, acknowledge: bool = False) -> dict:
    with acting_as_approver():
        return await changes.approve(id, acknowledge)


async def change(id: int) -> PendingChange:
    async with get_session_factory()() as session:
        return await session.get_one(PendingChange, id)


@EVERY_TYPE
async def test_update_waits_then_applies(pg_brain, name, record_type):
    brain = pg_brain(name)
    sample = SAMPLES[name, record_type]
    row = await sample.make()
    changes = Changes(service(brain))
    with acting_as(ACTOR_CONTRIBUTOR):
        waiting = await changes.propose_update(record_type, str(row.id), sample.fields)
    assert waiting["pending"] is True, waiting
    now = await reload(row)
    assert {k: getattr(now, k) for k in sample.fields} != sample.fields
    assert await versions() == []
    assert (await change(waiting["change_id"])).proposed_by == "contributor key"
    done = await approve(changes, waiting["change_id"])
    assert (done["approved"], done["status"], done["applied"]["updated"]) == (
        True,
        "approved",
        True,
    )
    now = await reload(row)
    assert {k: getattr(now, k) for k in sample.fields} == sample.fields
    assert (await change(waiting["change_id"])).reviewed_by == "devon"


@EVERY_TYPE
async def test_delete_waits_then_applies(pg_brain, name, record_type):
    brain = pg_brain(name)
    row = await SAMPLES[name, record_type].make()
    records = service(brain)
    changes = Changes(records)
    waiting = await changes.propose_delete(record_type, str(row.id))
    assert waiting["pending"] is True, waiting
    assert len((await records.find(record_type))["records"]) == 1
    assert (await approve(changes, waiting["change_id"]))["applied"]["deleted"] is True
    assert (await records.find(record_type))["records"] == []


async def test_dates_survive_the_queue(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "environment"].make()
    changes = Changes(service(brain))
    waiting = await changes.propose_update("environment", "prod-x", {"current_since": "2026-03-04"})
    await approve(changes, waiting["change_id"])
    assert (await reload(row)).current_since.isoformat() == "2026-03-04"


async def test_summary_shows_the_changed_fields_and_says_when_it_is_cut(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    changes = Changes(service(brain))
    short = await changes.propose_update("lesson", row.id, {"content": "new"})
    long = await changes.propose_update("lesson", row.id, {"content": "x" * 900})
    model, fields = proposed_sources(brain.records)["change"]
    assert model is PendingChange
    first = fields(await change(short["change_id"]))
    assert first["title"] == "Update lesson: old title"
    assert first["summary"] == "content\nOld: c\nNew: new"
    second = fields(await change(long["change_id"]))
    assert second["summary"].startswith(CUT_NOTE)
    assert len(second["summary"]) == SUMMARY_MAX
    assert isinstance(second["id"], int)


async def test_deleting_an_app_says_what_goes_with_it(pg_brain):
    brain = pg_brain("app")
    await samples.chunk()
    waiting = await Changes(service(brain)).propose_delete("app", "app-a")
    title = (await change(waiting["change_id"])).record_title
    assert title == "App, with 1 app_knowledge"


async def test_changed_record_needs_acknowledgment(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain)
    changes = Changes(records)
    waiting = await changes.propose_update("lesson", row.id, {"content": "proposed"})
    await records.update("lesson", row.id, {"content": "meanwhile"})
    refused = await approve(changes, waiting["change_id"])
    assert refused["error"] == "conflict_unacknowledged"
    assert (await reload(row)).content == "meanwhile"
    assert (await approve(changes, waiting["change_id"], True))["approved"] is True
    assert (await reload(row)).content == "proposed"


async def test_allowed_retired_address_needs_acknowledgment(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    book = AddressBook(current={}, retired={"192.0.2.9": "prod-vps"})
    changes = Changes(service(brain, book))
    text = {"content": "ssh 192.0.2.9"}
    assert (await changes.propose_update("lesson", row.id, text))["error"] == "retired_address"
    waiting = await changes.propose_update("lesson", row.id, text, allow_retired=True)
    refused = await approve(changes, waiting["change_id"])
    assert refused["error"] == "conflict_unacknowledged"
    assert (await approve(changes, waiting["change_id"], True))["approved"] is True


async def test_failed_embedding_keeps_change_pending(pg_brain, fake_openrouter):
    brain = pg_brain("app")
    row = await samples.chunk()
    changes = Changes(service(brain))
    waiting = await changes.propose_update("app_knowledge", str(row.id), {"content": "new"})
    fake_openrouter["error"] = RuntimeError("down")
    assert (await approve(changes, waiting["change_id"]))["error"] == "embedding_failed"
    assert (await change(waiting["change_id"])).status == "proposed"
    assert (await reload(row)).content == "old text"


async def test_deleted_record_keeps_change_pending(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain)
    changes = Changes(records)
    waiting = await changes.propose_update("lesson", row.id, {"content": "new"})
    await records.delete("lesson", row.id)
    assert (await approve(changes, waiting["change_id"]))["error"] == "not_found"
    assert (await change(waiting["change_id"])).status == "proposed"


async def test_change_is_decided_once(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    changes = Changes(service(brain))
    waiting = await changes.propose_update("lesson", row.id, {"content": "new"})
    await approve(changes, waiting["change_id"])
    again = await approve(changes, waiting["change_id"])
    assert again["error"] == "already_decided"
    with acting_as_approver():
        rejected = await changes.reject(waiting["change_id"], "no")
    assert rejected["error"] == "already_decided"


async def test_approve_needs_the_approver(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    changes = Changes(service(brain))
    waiting = await changes.propose_update("lesson", row.id, {"content": "new"})
    assert (await changes.approve(waiting["change_id"]))["error"] == "not_authorized"


@pytest.mark.parametrize(
    ("record_type", "fields", "error"),
    [
        ("rule", {"road_slug": "nope"}, "unknown_reference"),
        ("rule", {"severity": "LOUD"}, "invalid_value"),
        ("road", {"slug": "road-b"}, "in_use"),
    ],
)
async def test_impossible_change_is_refused_when_proposed(pg_brain, record_type, fields, error):
    brain = pg_brain("code")
    await SAMPLES["code", "rule"].make()
    id = "road-a" if record_type == "road" else 1
    result = await Changes(service(brain)).propose_update(record_type, id, fields)
    assert result["error"] == error


async def test_edit_made_while_proposing_needs_an_acknowledgement(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    edits = ["an edit made meanwhile"]

    async def slow_book():
        if edits:
            await service(brain).update("lesson", row.id, {"content": edits.pop()})
        return None

    changes = Changes(RecordService(brain.records, slow_book))
    waiting = await changes.propose_update("lesson", row.id, {"content": "proposed"})
    assert (await approve(changes, waiting["change_id"]))["error"] == "conflict_unacknowledged"
    assert (await reload(row)).content == "an edit made meanwhile"


async def test_conflict_still_shows_after_the_versions_are_purged(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain)
    changes = Changes(records)
    update = await changes.propose_update("lesson", row.id, {"content": "proposed"})
    delete = await changes.propose_delete("lesson", row.id)
    await records.update("lesson", row.id, {"content": "newer"})
    async with get_session_factory()() as session:
        await session.execute(sa.delete(RecordHistory))
        await session.commit()
    for waiting in (update, delete):
        assert await changes.has_moved(await change(waiting["change_id"])) is True
        result = await approve(changes, waiting["change_id"])
        assert result["error"] == "conflict_unacknowledged"


async def test_reject_waits_for_an_approval_in_progress(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    changes = Changes(service(brain))
    waiting = await changes.propose_update("lesson", row.id, {"content": "new"})
    id = waiting["change_id"]
    async with get_session_factory()() as approving:
        held = await approving.get(PendingChange, id, with_for_update=True)
        with acting_as_approver():
            rejecting = asyncio.create_task(changes.reject(id, "no"))
            await asyncio.sleep(0.3)
        assert not rejecting.done()
        held.status = "approved"
        await approving.commit()
    assert (await rejecting)["error"] == "already_decided"
    assert (await change(id)).status == "approved"
