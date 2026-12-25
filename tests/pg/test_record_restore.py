"""Delete, history, and restore, for every record type a brain holds."""

import pytest
import sqlalchemy as sa

from src.core.address_guard import AddressBook
from src.core.db import get_session_factory
from tests.pg import samples
from tests.pg.samples import EVERY_TYPE, SAMPLES, reload, service, versions


async def raw(table: str) -> list[dict]:
    """Every row as Postgres sees it, embeddings included."""
    async with get_session_factory()() as session:
        rows = await session.scalars(sa.text(f"SELECT to_jsonb(t) FROM {table} t ORDER BY id"))
        return list(rows)


@EVERY_TYPE
async def test_delete_and_restore_round_trip(pg_brain, name, record_type):
    brain = pg_brain(name)
    row = await SAMPLES[name, record_type].make()
    table = type(row).__tablename__
    before = await raw(table)
    records = service(brain)
    deleted = await records.delete(record_type, str(row.id))
    assert deleted["deleted"] is True, deleted
    assert await raw(table) == []
    assert (await records.find(record_type))["records"] == []
    (listed,) = (await records.history(record_type))["deleted"]
    assert (listed["id"], listed["version"]) == (deleted["id"], deleted["version"])
    restored = await records.restore(record_type, str(row.id))
    assert restored["restored"] is True, restored
    assert await raw(table) == before
    assert (await records.history(record_type))["deleted"] == []


async def test_deleted_record_is_named_by_its_natural_key(pg_brain):
    brain = pg_brain("infra")
    await SAMPLES["infra", "version"].make()
    records = service(brain)
    await records.delete("version", "pkg")
    (entry,) = (await records.history("version", "pkg"))["versions"]
    assert (entry["change"], entry["by"]) == ("deleted", "system")
    assert (await records.restore("version", "pkg"))["restored"] is True


async def test_deleted_title_can_be_reused_and_then_blocks_restore(pg_brain):
    brain = pg_brain("infra")
    lesson = SAMPLES["infra", "lesson"]
    row = await lesson.make()
    records = service(brain)
    await records.delete("lesson", row.id)
    second = await lesson.make()
    result = await records.restore("lesson", row.id)
    assert result == {"error": "duplicate", "fields": ["title"], "id": second.id}
    assert [r["id"] for r in await raw("lessons")] == [second.id]


async def test_deleting_an_app_takes_and_restores_its_knowledge(pg_brain):
    brain = pg_brain("app")
    first = await samples.chunk("one")
    await samples.chunk("two", supersedes_id=first.id)
    apps, chunks = await raw("apps"), await raw("app_knowledge")
    records = service(brain)
    deleted = await records.delete("app", "app-a")
    assert deleted["also_deleted"] == {"app_knowledge": 2}
    assert await raw("app_knowledge") == []
    alone = await records.restore("app_knowledge", str(first.id))
    assert alone == {"error": "unknown_reference", "fields": ["app_id"]}
    restored = await records.restore("app", "app-a")
    assert restored["also_restored"] == {"app_knowledge": 2}
    assert (await raw("apps"), await raw("app_knowledge")) == (apps, chunks)


async def test_restoring_an_app_leaves_a_chunk_deleted_earlier(pg_brain):
    brain = pg_brain("app")
    earlier = await samples.chunk("one")
    kept = await samples.chunk("two")
    records = service(brain)
    await records.delete("app_knowledge", str(earlier.id))
    await records.delete("app", "app-a")
    await records.restore("app", "app-a")
    assert [r["id"] for r in await raw("app_knowledge")] == [str(kept.id)]


async def test_road_in_use_is_refused_with_counts(pg_brain):
    brain = pg_brain("code")
    await SAMPLES["code", "rule"].make()
    result = await service(brain).delete("road", "road-a")
    assert result == {"error": "in_use", "used_by": {"rule": 1}}
    assert await versions() == []


async def test_replaced_chunk_can_be_deleted(pg_brain):
    brain = pg_brain("app")
    old = await samples.chunk("one")
    new = await samples.chunk("two", supersedes_id=old.id)
    assert (await service(brain).delete("app_knowledge", str(old.id)))["deleted"] is True
    assert (await reload(new)).supersedes_id == old.id


@EVERY_TYPE
async def test_restoring_a_version_can_be_undone(pg_brain, name, record_type):
    brain = pg_brain(name)
    sample = SAMPLES[name, record_type]
    row = await sample.make()
    records = service(brain)
    changed = await records.update(record_type, str(row.id), sample.fields)
    restored = await records.restore(record_type, str(row.id), changed["replaced_version"])
    assert restored["restored"] is True, restored
    record = brain.records[record_type]
    now = await reload(row)
    for column in (*sample.fields, *(c for c in record.derived if c != "embedding")):
        assert getattr(now, column) == getattr(row, column)
    if "embedding" in record.derived:
        assert list(now.embedding) == samples.VECTOR
    await records.restore(record_type, str(row.id), restored["replaced_version"])
    again = await reload(row)
    assert {k: getattr(again, k) for k in sample.fields} == sample.fields


async def test_restoring_a_version_keeps_status_and_review(pg_brain):
    from src.brains.infra.models import Lesson

    brain = pg_brain("infra")
    row = await samples.save(Lesson(title="t", content="old", status="proposed"))
    records = service(brain)
    changed = await records.update("lesson", row.id, {"content": "new"})
    async with get_session_factory()() as session:
        lesson = await session.get_one(Lesson, row.id)
        lesson.status, lesson.reviewed_by = "approved", "devon"
        await session.commit()
    await records.restore("lesson", row.id, changed["replaced_version"])
    now = await reload(row)
    assert (now.content, now.status, now.reviewed_by) == ("old", "approved", "devon")


async def test_live_record_needs_a_version_of_its_own(pg_brain):
    from src.brains.infra.models import Lesson

    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    other = await samples.save(Lesson(title="other", content="c"))
    records = service(brain)
    assert (await records.restore("lesson", row.id))["error"] == "version_required"
    changed = await records.update("lesson", other.id, {"content": "x"})
    result = await records.restore("lesson", row.id, changed["replaced_version"])
    assert result["error"] == "version_not_found"
    assert (await records.restore("lesson", 999))["error"] == "not_found"


async def test_deleted_record_comes_back_with_an_older_version(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain)
    changed = await records.update("lesson", row.id, {"content": "new"})
    await records.delete("lesson", row.id)
    await records.restore("lesson", row.id, changed["replaced_version"])
    assert (await reload(row)).content == "c"


async def test_restore_works_after_a_new_not_null_column(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain)
    await records.delete("lesson", row.id)
    async with get_session_factory()() as session:
        await session.execute(
            sa.text("ALTER TABLE lessons ADD COLUMN extra text NOT NULL DEFAULT 'filled'")
        )
        await session.commit()
    assert (await records.restore("lesson", row.id))["restored"] is True
    assert [r["extra"] for r in await raw("lessons")] == ["filled"]


async def test_restore_checks_retired_addresses(pg_brain):
    from src.brains.infra.models import Lesson

    brain = pg_brain("infra")
    row = await samples.save(Lesson(title="t", content="ssh 192.0.2.9"))
    records = service(brain, AddressBook(current={}, retired={"192.0.2.9": "prod-vps"}))
    await records.delete("lesson", row.id)
    assert (await records.restore("lesson", row.id))["error"] == "retired_address"
    assert (await records.restore("lesson", row.id, allow_retired=True))["restored"] is True


async def test_history_lists_versions_newest_first_without_embeddings(pg_brain):
    brain = pg_brain("app")
    row = await samples.chunk()
    records = service(brain)
    await records.update("app_knowledge", str(row.id), {"content": "two"})
    await records.update("app_knowledge", str(row.id), {"content": "three"})
    listed = (await records.history("app_knowledge", str(row.id)))["versions"]
    assert [v["record"]["content"] for v in listed] == ["two", "old text"]
    assert all("embedding" not in v["record"] for v in listed)
    assert [v["change"] for v in listed] == ["updated", "updated"]


@pytest.mark.parametrize("method", ["history", "delete"])
async def test_unknown_record_is_not_found(pg_brain, method):
    brain = pg_brain("infra")
    result = await getattr(service(brain), method)("lesson", 999)
    assert result == {"error": "not_found", "record_type": "lesson", "id": 999}
