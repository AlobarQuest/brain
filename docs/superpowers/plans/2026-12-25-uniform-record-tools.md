# Uniform record tools implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give all four brains the same `find`, `add`, `update`, `delete`, `history`, and `restore` tools, with old versions kept for 90 days.

**Architecture:** A Postgres trigger on every record table copies the old row to `record_history`. One service in `src/core` reads each brain's `records` declaration and does every write. The MCP tools, the approval path, and the admin screen are thin layers over that service.

**Tech Stack:** Python 3.14, FastAPI, FastMCP 4, SQLAlchemy async, Alembic, Postgres 16 with pgvector, pytest.

**Spec:** `docs/superpowers/specs/2026-12-25-uniform-record-tools-design.md`

## Global constraints

- No existing tool name, input, response, or REST route changes. Six tools are added; Open Brain also gains `approve`, `reject`, and `/api/proposed`.
- Existing update tools keep applying at once. An approver's `update` and `delete` apply at once. A contributor's wait.
- No new dependency. No per-brain branches in `src/core`.
- `HISTORY_DAYS` defaults to 90.
- Migrations: app `0010`, infra `0008`, open `0004`, code `0005`.
- Fix forward. `ci.yml` keeps polling `/api/health`.
- Every task ends with `make check` green and a commit that carries the session's attribution lines.

## Review focus

1. A long text whose only change is its line endings, sent from a browser: no new version is saved (Task 8).
2. Clearing an optional field: it becomes empty, and a required field is refused, not blanked (Tasks 3 and 8).
3. Restoring after a migration added a `NOT NULL` column with a default: the restore works (Task 4).
4. Two updates of one record at the same time: both versions are in the history (Task 3).
5. A proposed update to a record that is deleted before approval: approving returns `not_found`, and the proposal stays pending (Task 5).

## Files

| File | Responsibility |
|---|---|
| `src/core/records.py` | `RecordType` with everything a type declares |
| `src/core/history.py` | `RecordHistory`, who is calling, purge |
| `src/core/history_ddl.py` | Trigger and table DDL, called by the migrations |
| `src/core/record_service.py` | `find`, `add`, `update`, `delete`, `history`, `restore`, `erase` |
| `src/core/changes.py` | `PendingChange`: propose and apply |
| `src/core/record_tools.py` | The six MCP tools |
| `src/core/seeding.py` | The `seeded` ledger |
| `tests/pg/` | Tests that need Postgres |

---

### Task 1: Postgres test harness and contract snapshot

**Files:** Create `tests/pg/conftest.py`, `tests/core/test_public_contract.py`, `tests/core/public_contract.json`.

**Produces:** fixture `pg_brain(name: str) -> module`, which points settings at a fresh, fully migrated database for that brain; constant `BRAINS = ("app", "infra", "open", "code")`.

- [ ] Write `public_contract.json` from commit `c94d07b`: for each brain, every tool's `parameters` and every route's method and path.
- [ ] Write `test_public_contract`: for each brain, every tool in the snapshot exists with equal `parameters`, and every route exists. Extra tools are allowed. Run it: PASS. Change one input name locally and run it: FAIL. Undo.
- [ ] Write the fixture. It uses `TEST_POSTGRES_URL` when set. Otherwise it starts one `pgvector/pgvector:pg16` container for the session on a free loopback port and removes it at the end. Without either, it fails; it never skips. It migrates one template database for each brain with Alembic, then clones it for each test with `CREATE DATABASE ... TEMPLATE`. This works on GitHub's runners with no workflow change.
- [ ] Write `test_schema_is_current`: each cloned database is at its Alembic head. Commit.

### Task 2: History, triggers, and who made the change

**Files:** Create `src/core/history.py`, `src/core/history_ddl.py`, four migrations, `tests/pg/test_history.py`. Modify `src/core/db.py`, `src/core/auth.py`, `src/core/config.py`, `src/core/app.py`, `src/core/admin/tools.py`.

**Produces:**
- `RecordHistory(id, record_type, record_id: str, op: "UPDATE"|"DELETE", tx: int, actor, at, snapshot: dict)`.
- `caller: ContextVar[str]`, default `"system"`; values `"approver key"`, `"contributor key"`, `"admin screen"`.
- `create_history_tables(op)`, `drop_history_tables(op)`, `track(op, record_type, table, ignore=("updated_at",))`, `untrack(op, table)`. The first also creates `pending_changes` and `seeded`.
- `async purge(session, days: int) -> int`.

- [ ] Write failing tests: `test_every_record_type_is_tracked` (for each brain, each entry in `records` has the trigger on its table); `test_bulk_update_is_saved` (App `KnowledgeRepository.deactivate` leaves one entry whose snapshot has `is_active` true); `test_bookkeeping_only_update_saves_nothing` (`mark_onboarding_status`); `test_actor_comes_from_the_key` (`update_rule` over HTTP `/mcp` with each key, and the admin runner, record the three values); `test_purge_keeps_newer_entries`.
- [ ] Add the DDL. The trigger is `AFTER UPDATE OR DELETE ... FOR EACH ROW`, compares `to_jsonb(OLD)` and `to_jsonb(NEW)` without the ignored columns, and reads `current_setting('brain.actor', true)`. App ignores `updated_at`, `onboarding_status`, `last_onboarded_at`, and `last_onboarding_error`.
- [ ] In App's migration, drop `app_knowledge_supersedes_id_fkey`, and set `is_active = false` where the status is `deprecated` or `superseded`, before adding the trigger.
- [ ] Set `caller` in the key middleware and in `ToolRunner._call`. Give the session factory a session class whose `after_begin` event runs `set_config('brain.actor', ..., true)` on Postgres only.
- [ ] Purge at startup and every 24 hours from the public app's lifespan. A failed purge is logged and doesn't stop the server.
- [ ] Run each migration down and up. Commit.

### Task 3: Declare types, find, and update

**Files:** Modify `src/core/records.py` and the four brains' `__init__.py`. Create `src/core/record_service.py`, `tests/pg/test_record_service.py`.

**Produces:**
- `RecordType` gains `key: str = "id"`, `editable: tuple[str, ...]`, `derived: tuple[str, ...] = ()`, `prepare: Prepare | None = None`, `add: str | Adder | None = None`, `guard_addresses: bool = True`. `delete` is removed in Task 8.
- `Prepare = Callable[[AsyncSession, Any, dict[str, Any]], Awaitable[dict[str, Any]]]`: gets the row and the checked fields, and returns every column to set.
- `class RecordError(Exception)` with `.payload: dict`.
- `edit_model(record) -> type[BaseModel]`, built from the columns: strict names, ISO dates, `None` only where the column allows it.
- `class RecordService(records, address_book)` with `find(record_type, text, limit=50)`, `update(record_type, id, fields, *, allow_retired=False)`, and `resolve(session, record_type, id, *, lock=False)`.

Editable fields:

| Type | Key | Editable | Derived or checked in `prepare` |
|---|---|---|---|
| infra rule | `id` | severity, category, rule, reason, source_app, check | |
| infra lesson | `id` | title, content, app, tags, severity | |
| infra combo | `name` | name, description, packages, ecosystem, flavor, confirmed_in | |
| infra version | `package` | package, canonical, min_allowed, blocked_above, reason, confirmed_in, ecosystem | |
| infra environment | `role` | description, provider, location, addresses, current_since, previous | `set_environment`'s checks and rotation; `guard_addresses=False` |
| code road | `slug` | slug, name, category, status, summary, decided_approach, home, owner_standard, adr_ref, last_validated_at, validation_note | |
| code rule | `id` | road_slug, category, severity, rule, reason, source, check, good_example, bad_example | |
| code lesson | `id` | road_slug, title, content, tags, source_app | |
| code exemplar | `id` | road_slug, label, location, note | |
| app app | `slug` | slug, name, description, tech_stack, repo_path, deployment_url, github_repo, environments, status, tags | `update_app`'s checks; a slug with knowledge is `in_use`; registers the repository |
| app repository | `github_repo` | default_branch_landing, default_branch_landing_evidence | evidence required; stamps the date; `unknown` clears all three |
| app knowledge | `id` | knowledge_type, content | content_hash, embedding, metadata |
| open thought | `id` | content | embedding, metadata |

- [ ] Write failing tests: `test_update_keeps_id_and_saves_old_version` for every type; `test_unknown_field_lists_editable_ones` (`status` on a lesson returns `invalid_fields`); `test_required_field_cannot_be_cleared`; `test_same_values_save_nothing`; `test_taken_title_returns_duplicate_with_id`, also for a hidden record; `test_unknown_road_returns_unknown_reference`; `test_retired_address_is_refused_unless_allowed`; `test_duplicate_check_is_refused`; `test_raising_to_block_applies_at_once`; `test_update_keeps_status`; `test_applicability_follows_fields`; `test_environment_update_rotates_previous`; `test_knowledge_update_rebuilds_embedding_and_hash`; `test_failed_embedding_changes_nothing`; `test_concurrent_updates_keep_both_versions`; `test_find_returns_hidden_records_with_status`.
- [ ] Implement. `update` locks the row with `FOR UPDATE`, and builds embeddings before the transaction. Integrity errors map by SQLSTATE: `23505` to `duplicate` with the other record's ID, `23503` to `in_use` or `unknown_reference`, `23514` to `invalid_value`. Any key in the row's `applicability` that is also in `fields` is updated.
- [ ] Commit.

### Task 4: Delete, history, restore, and erase

**Files:** Modify `src/core/record_service.py`. Test: `tests/pg/test_record_restore.py`.

**Produces:** `delete(record_type, id)`, `history(record_type, id=None, limit=50)`, `restore(record_type, id, version=None, *, allow_retired=False)`, `erase(record_type, id)`.

- [ ] Write failing tests: `test_delete_and_restore_round_trip` for every type (the row is equal as JSON, with its embedding); `test_deleted_record_leaves_every_read`; `test_deleted_title_can_be_reused_and_blocks_restore` (`duplicate`); `test_deleting_an_app_takes_and_restores_its_knowledge`; `test_road_with_rules_is_refused_with_counts`; `test_replaced_chunk_can_be_deleted`; `test_restoring_a_version_keeps_status`; `test_restore_can_be_undone`; `test_restore_works_after_a_new_not_null_column`; `test_restore_checks_retired_addresses`; `test_history_without_id_lists_only_records_still_deleted`; `test_erase_leaves_no_copy` (no table in the database contains the text).
- [ ] Implement. Find dependents from the mapped foreign keys: `CASCADE` ones go along, others refuse. Restore a deleted record with every other row deleted in the same `tx`, parents first, through `jsonb_populate_record`, naming only the columns that the snapshot holds. `erase` clears the row, its history, its pending changes, and `arguments`, `before`, and `result` in `admin_log`, for the same group.
- [ ] Commit.

### Task 5: Changes that wait for approval

**Files:** Create `src/core/changes.py`, `tests/pg/test_changes.py`. Modify `src/core/governance.py`, `src/core/proposed.py`, `src/brains/open/__init__.py`.

**Produces:** `PendingChange(GovernanceMixin)` with `id: int`, `action: "update"|"delete"`, `record_type`, `record_id`, `fields`, `before`, `base_version`, `allow_retired`, `created_at`; `CHANGE: RecordType`; `propose(...) -> dict` returning `{"pending": True, "change_id": int}`; `apply(change_id, acknowledge) -> dict`.

- [ ] Write failing tests: `test_contributor_update_waits`; `test_proposed_lists_change_for_the_dashboard` (record type `change`, integer ID, summary of at most 500 characters that starts with the review note when cut); `test_approve_applies_and_reports_approved`; `test_reject_leaves_record_alone`; `test_changed_record_needs_acknowledgment`; `test_failed_embedding_keeps_change_pending`; `test_deleted_record_keeps_change_pending`; `test_change_cannot_be_approved_twice`; `test_contributor_restore_is_refused`; `test_open_brain_has_approve_reject_and_no_deprecate`.
- [ ] Implement. `approve` hands the type `change` to `changes.apply`; `reject` uses the shared path. `register_governance_tools` gains `deprecate: bool = True`.
- [ ] Commit.

### Task 6: The six tools

**Files:** Create `src/core/record_tools.py`, `tests/pg/test_record_tools.py`. Modify the four brains' `__init__.py` and `src/brains/open/tools/thoughts.py`.

**Produces:** `register_record_tools(mcp, records, address_book=fetch_address_book) -> RecordService`.

- [ ] Write failing tests: `test_tools_are_identical_in_every_brain` (names, inputs, and descriptions); `test_round_trip_over_http` for every type (add, find, update, history, delete, restore through `/mcp`); `test_add_refuses_an_existing_key` for version, environment, app, and repository; `test_add_returns_the_existing_tools_response`; `test_add_combo_follows_governance`; `test_add_thought_returns_id`.
- [ ] Implement. `add` calls the type's add tool in-process, so its inputs and checks apply. A combo is inserted with `proposed_defaults`. Infra passes its own address book. Each description says when to use the tool and whether the change waits.
- [ ] Run `test_public_contract`: PASS. Commit.

### Task 7: Starter data stays deleted

**Files:** Create `src/core/seeding.py`, `tests/pg/test_seeding.py`. Modify both `seed.py` files.

**Produces:** `async unseeded(session, record_type, keys) -> set[str]`, `async mark_seeded(session, record_type, keys)`.

- [ ] Write failing tests: `test_retitled_starter_lesson_is_not_added_again`; `test_purged_starter_rule_stays_gone`; `test_new_starter_record_still_loads`; `test_first_start_on_a_populated_database_changes_no_record`.
- [ ] Implement. `--force` keeps its current behavior. Commit.

### Task 8: Admin screen

**Files:** Modify `src/core/admin/{app,pages,forms,tools}.py`, `src/core/records.py`, `tests/core/test_admin.py`. Create `tests/pg/test_admin_records.py`.

**Produces:** `GET` and `POST /records/{name}/{id}/edit`, `GET /records/{name}/{id}/history`, `GET /deleted/{name}`, and an admin-only `erase` tool.

- [ ] Write failing tests: `test_edit_form_has_every_editable_field_filled_in`; `test_edit_sends_only_changed_fields`; `test_line_ending_change_saves_nothing`; `test_blank_optional_field_is_cleared`; `test_bad_value_keeps_what_was_typed`; `test_delete_confirms_and_names_dependents`; `test_deleted_page_restores`; `test_history_page_restores_a_version`; `test_pending_change_shows_full_old_and_new_text`; `test_erase_is_admin_only`; `test_every_write_is_logged`.
- [ ] Implement. Edit posts go through `ToolRunner.run("update", ...)`, so `admin_log` records them. Remove `delete_permanently` and `RecordType.delete`.
- [ ] View each page in light and dark in a browser. Commit.

### Task 9: Document, review, and ship

- [ ] Update `docs/operations/admin-screen.md`, and add `docs/operations/record-tools.md`: the tools, who waits, restoring, erasing, and adding a record type. Link it from `CLAUDE.md`, and add the trigger rule to its invariants. Close the Code Brain `update_rule` backlog item in `PROJECT.md`.
- [ ] Build the image and run all four brains against Postgres, starting from databases at the current production revision with data in them. Start each twice.
- [ ] Run the estate dashboard's own `approve` and `reject` functions against a local brain.
- [ ] Run `make check`, `/code-review`, the risk check, and `vendor-review`. Fix what they find.
- [ ] Open the pull request and merge it when checks pass. Confirm the revision, the Alembic head, the triggers, and one read through each connector on all four brains.
- [ ] In production, add, update, delete, and restore one test record in each brain, then erase it.
