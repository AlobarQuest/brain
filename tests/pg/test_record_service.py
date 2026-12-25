"""Find and update, for every record type a brain holds."""

import asyncio
import importlib
from datetime import date

import pytest

from src.core.address_guard import AddressBook
from src.core.record_store import as_dict, columns
from tests.pg import samples
from tests.pg.conftest import BRAINS
from tests.pg.samples import EVERY_TYPE, NEW_VECTOR, SAMPLES, reload, service, versions


def test_every_registered_type_has_a_sample():
    registered = {
        (b, t) for b in BRAINS for t in importlib.import_module(f"src.brains.{b}").records
    }
    assert set(SAMPLES) == registered


@EVERY_TYPE
async def test_update_keeps_id_and_saves_old_version(pg_brain, name, record_type):
    brain = pg_brain(name)
    sample = SAMPLES[name, record_type]
    row = await sample.make()
    result = await service(brain).update(record_type, str(row.id), sample.fields)
    assert result["updated"] is True, result
    assert (result["id"], result["changed"]) == (
        row.id if isinstance(row.id, int) else str(row.id),
        list(sample.fields),
    )
    now = await reload(row)
    assert {k: getattr(now, k) for k in sample.fields} == sample.fields
    (old,) = await versions()
    assert (old.record_type, old.record_id, old.id) == (
        record_type,
        str(row.id),
        result["replaced_version"],
    )
    assert {k: old.snapshot[k] for k in sample.fields} == {
        k: as_dict(row)[k] for k in sample.fields
    }


@EVERY_TYPE
async def test_same_values_save_nothing(pg_brain, name, record_type):
    brain = pg_brain(name)
    row = await SAMPLES[name, record_type].make()
    fields = {
        k: as_dict(row)[columns(type(row))[k].name] for k in brain.records[record_type].editable
    }
    result = await service(brain).update(record_type, str(row.id), fields)
    assert result == {"updated": False, "record_type": record_type, "id": result["id"]}
    assert await versions() == []


async def test_natural_key_names_the_record(pg_brain):
    brain = pg_brain("infra")
    await SAMPLES["infra", "version"].make()
    result = await service(brain).update("version", "pkg", {"canonical": "3.0"})
    assert result["updated"] is True


@pytest.mark.parametrize("bad_id", ["999", "word", str(2**40), ""])
async def test_unusable_id_is_not_found(pg_brain, bad_id):
    brain = pg_brain("infra")
    result = await service(brain).update("lesson", bad_id, {"title": "t"})
    assert result["error"] == "not_found"


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"status": "deprecated"}, "status"),
        ({"title": None}, "title"),
        ({"title": "  "}, "title"),
        ({"tags": "not a list"}, "tags"),
        ({}, None),
    ],
)
async def test_bad_fields_are_refused_and_editable_ones_listed(pg_brain, fields, problem):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    result = await service(brain).update("lesson", row.id, fields)
    assert result["error"] == ("invalid_fields" if fields else "no_fields")
    assert result["editable"] == ["title", "content", "app", "tags", "severity"]
    assert problem is None or problem in result["fields"]
    assert await versions() == []


async def test_optional_field_can_be_cleared(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "rule"].make()
    assert (await service(brain).update("rule", row.id, {"check": None}))["updated"] is True
    assert (await reload(row)).check is None


async def test_taken_title_names_the_other_record_even_when_hidden(pg_brain):
    from src.brains.infra.models import Lesson

    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    other = await samples.save(Lesson(title="taken", content="c", status="deprecated"))
    result = await service(brain).update("lesson", row.id, {"title": "taken"})
    assert result == {"error": "duplicate", "fields": ["title"], "id": other.id}


async def test_unknown_road_and_bad_severity_are_explained(pg_brain):
    brain = pg_brain("code")
    row = await SAMPLES["code", "rule"].make()
    result = await service(brain).update("rule", row.id, {"road_slug": "nope"})
    assert result == {"error": "unknown_reference", "fields": ["road_slug"]}
    result = await service(brain).update("rule", row.id, {"severity": "LOUD"})
    assert result == {"error": "invalid_value", "constraint": "rules_severity_check"}


async def test_road_slug_in_use_cannot_change(pg_brain):
    brain = pg_brain("code")
    await SAMPLES["code", "rule"].make()
    result = await service(brain).update("road", "road-a", {"slug": "road-b"})
    assert result == {"error": "in_use", "fields": ["slug"]}


async def test_app_slug_with_knowledge_cannot_change(pg_brain):
    brain = pg_brain("app")
    await samples.chunk()
    result = await service(brain).update("app", "app-a", {"slug": "app-b"})
    assert (result["error"], result["fields"]) == ("in_use", ["slug"])


async def test_retired_address_is_refused_unless_allowed(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain, AddressBook(current={}, retired={"192.0.2.9": "prod-vps"}))
    change = {"content": "ssh 192.0.2.9"}
    refused = await records.update("lesson", row.id, change)
    assert (refused["error"], refused["matches"][0]["role"]) == ("retired_address", "prod-vps")
    assert await versions() == []
    allowed = await records.update("lesson", row.id, change, allow_retired=True)
    assert allowed["updated"] is True


async def test_duplicate_check_is_refused(pg_brain):
    from src.brains.infra.models import Rule

    brain = pg_brain("infra")
    values = {"severity": "WARN", "category": "c", "reason": "r", "status": "approved"}
    await samples.save(Rule(rule="one", check={"a": 1}, authority="required", **values))
    row = await samples.save(Rule(rule="two", check={"a": 2}, **values))
    result = await service(brain).update("rule", row.id, {"check": {"a": 1}})
    assert (result["error"], result["fields"]) == ("duplicate", ["check"])


async def test_update_keeps_status_and_applicability_follows(pg_brain):
    from src.brains.infra.models import Rule

    brain = pg_brain("infra")
    row = await samples.save(
        Rule(
            severity="WARN",
            category="old",
            rule="r",
            reason="r",
            status="deprecated",
            applicability={"category": "old", "source_app": None},
        )
    )
    await service(brain).update("rule", row.id, {"category": "new", "severity": "BLOCK"})
    now = await reload(row)
    assert (now.status, now.severity) == ("deprecated", "BLOCK")
    assert now.applicability == {"category": "new", "source_app": None}


async def test_environment_update_rotates_previous(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "environment"].make()
    result = await service(brain).update(
        "environment", "prod-x", {"addresses": {"ipv4": "192.0.2.2"}, "provider": "new host"}
    )
    assert result["updated"] is True
    assert (await reload(row)).previous == [
        {
            "addresses": {"ipv4": "192.0.2.1"},
            "provider": "old host",
            "until": date.today().isoformat(),
        }
    ]
    bad = await service(brain).update("environment", "prod-x", {"addresses": {"ipv4": "x"}})
    assert bad["error"] == "invalid_addresses"


async def test_repository_landing_needs_evidence_and_can_be_withdrawn(pg_brain):
    brain = pg_brain("app")
    row = await SAMPLES["app", "repository"].make()
    records = service(brain)
    bare = await records.update("repository", "O/r", {"default_branch_landing": "inert"})
    assert bare["fields"] == ["default_branch_landing_evidence"]
    await records.update("repository", "O/r", SAMPLES["app", "repository"].fields)
    assert (await reload(row)).default_branch_landing_determined_at is not None
    await records.update("repository", "O/r", {"default_branch_landing": "unknown"})
    now = await reload(row)
    assert now.default_branch_landing is None
    assert now.default_branch_landing_evidence is None
    assert now.default_branch_landing_determined_at is None


@pytest.mark.parametrize(("name", "make"), [("app", "chunk"), ("open", "thought")])
async def test_new_text_rebuilds_search_data(pg_brain, name, make):
    brain = pg_brain(name)
    row = await getattr(samples, make)()
    (record_type,) = [t for t, r in brain.records.items() if r.model is type(row)]
    await service(brain).update(record_type, str(row.id), {"content": "new text"})
    now = await reload(row)
    assert list(now.embedding) == NEW_VECTOR
    assert now.metadata_["topics"] == ["new"]
    if name == "app":
        from src.brains.app.services.hash import compute_content_hash

        assert now.content_hash == compute_content_hash("new text")


async def test_failed_embedding_changes_nothing(pg_brain, fake_openrouter):
    brain = pg_brain("app")
    row = await samples.chunk()
    fake_openrouter["error"] = RuntimeError("OpenRouter request failed: 500")
    result = await service(brain).update("app_knowledge", str(row.id), {"content": "new"})
    assert result["error"] == "embedding_failed"
    assert (await reload(row)).content == "old text"
    assert await versions() == []


async def test_knowledge_text_already_captured_is_a_duplicate(pg_brain):
    brain = pg_brain("app")
    row = await samples.chunk()
    other = await samples.chunk("taken")
    result = await service(brain).update("app_knowledge", str(row.id), {"content": "taken"})
    assert result == {"error": "duplicate", "fields": ["content"], "id": str(other.id)}


async def test_concurrent_updates_keep_both_versions(pg_brain):
    brain = pg_brain("infra")
    row = await SAMPLES["infra", "lesson"].make()
    records = service(brain)
    results = await asyncio.gather(
        *(records.update("lesson", row.id, {"content": f"v{n}"}) for n in range(5))
    )
    assert all(r["updated"] for r in results)
    assert len({r["replaced_version"] for r in results}) == 5
    kept = {v.snapshot["content"] for v in await versions()} | {(await reload(row)).content}
    assert kept == {"c", "v0", "v1", "v2", "v3", "v4"}


async def test_find_returns_hidden_records_with_status(pg_brain):
    from src.brains.infra.models import Lesson

    brain = pg_brain("infra")
    row = await samples.save(Lesson(title="needle one", content="c", status="deprecated"))
    await samples.save(Lesson(title="other", content="c", status="approved"))
    found = await service(brain).find("lesson", "NEEDLE")
    assert found == {
        "records": [{"id": row.id, "title": "needle one", "status": "deprecated", "summary": "c"}]
    }
    unknown = await service(brain).find("nope", "x")
    assert unknown == {"error": "unknown_record_type", "allowed": list(brain.records)}
    version = SAMPLES["infra", "version"]
    await version.make()
    (entry,) = (await service(brain).find("version", "pkg"))["records"]
    assert entry["package"] == "pkg" and "status" not in entry


def test_importing_every_brain_builds_its_edit_models():
    from src.core.record_service import edit_model

    for name in BRAINS:
        for record in importlib.import_module(f"src.brains.{name}").records.values():
            assert list(edit_model(record).model_fields) == list(record.editable)


async def test_an_id_wins_over_a_name_that_looks_like_one(pg_brain):
    records = service(pg_brain("code"))
    first = await samples.road("alpha")
    other = await samples.road(str(first.id))
    result = await records.update("road", str(first.id), {"summary": "changed"})
    assert result["id"] == first.id
    assert (await reload(other)).summary != "changed"
    assert (await records.delete("road", first.id))["id"] == first.id
    assert (await records.update("road", other.slug, {"summary": "by name"}))["id"] == other.id


async def test_moving_an_environment_starts_a_new_date(pg_brain):
    records = service(pg_brain("infra"))
    row = await SAMPLES["infra", "environment"].make()
    await records.update("environment", "prod-x", {"addresses": {"ipv4": "203.0.113.77"}})
    moved = await reload(row)
    assert moved.current_since == date.today()
    assert moved.previous[-1]["until"] == date.today().isoformat()
    before = {"addresses": row.addresses, "current_since": "2026-03-04"}
    await records.update("environment", "prod-x", before)
    assert (await reload(row)).current_since == date(2026, 3, 4)


async def test_slug_of_an_app_with_hidden_knowledge_stays(pg_brain):
    records = service(pg_brain("app"))
    row = await samples.chunk("old", status="deprecated")
    assert row.is_active is False
    assert (await records.update("app", "app-a", {"slug": "app-b"}))["error"] == "in_use"
