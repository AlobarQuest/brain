# Record tools

Every brain has the same six tools for every type of record it holds: `find`, `add`, `update`,
`delete`, `history`, and `restore`. The code is in `src/core/record_tools.py` and is shared by all
four brains. The older tools, such as `add_lesson` and `update_rule`, work as before.

A record can be named by its ID, or by its slug, package, role, or name. If a value could be both, the ID
wins.

## Who can change what

| Caller | `add` | `update`, `delete` | `restore` | `find`, `history` |
|---|---|---|---|---|
| Approver key | Same as the brain's own add tool | At once | Yes | Yes |
| Admin screen | Same as the brain's own add tool | At once | Yes | Yes |
| Contributor key | Same as the brain's own add tool | Waits for approval | No | Yes |

`history` names the way in that a change used: `approver key`, `contributor key`, `admin screen`, or
`system`. It can't tell Devon from an agent that holds the approver key.

## What a change keeps

A Postgres trigger, `keep_version`, copies the old row into `record_history` on every update and
delete, whichever tool or code path made it. An update that touches only bookkeeping columns, such as
`updated_at`, saves nothing.

Versions are kept for `HISTORY_DAYS` (90 by default). The public app removes older ones at startup and
once a day. After that, a deleted record can't be restored. `admin_log` isn't purged.

## Changes that wait

A contributor's update or delete is stored in `pending_changes`, and the record stays as it is. It
appears on the admin screen's pending page and in `/api/proposed` with the record type `change`. Use
`approve` and `reject` with that type and the change's ID.

If the record changed after the proposal, approving returns `conflict_unacknowledged` until the
reviewer acknowledges it. `/api/proposed` cuts a long summary short and says so. The admin screen shows
the full text.

## Restore a record

- To bring back a deleted record, call `restore` with its ID, or use the **Deleted records** link on
  the admin screen. An app comes back with the knowledge that was deleted with it.
- To bring back an old version, take its number from `history` and pass it as `version`. The status
  and approval details don't change.

If another record now uses the title or slug, `restore` returns `duplicate` and changes nothing.

## Erase a record for good

For a secret or private text saved by mistake, use **Erase for good** on the admin screen. It removes
the record, its versions, its proposed changes, and its text in `admin_log`. You can't undo it, and
agents don't have it. If the text was a secret, rotate the secret as well.

Erase covers the brain's own database. Database backups keep their copies until they expire, and
another record that quotes the text keeps its copy. After
the old versions are purged, erase clears log entries by the record's type and ID, so an entry about
another record that quotes an old text stays.

## Starter records

Infra Brain and Code Brain load starter records from `seed/data.json` at startup. The `seeded` table
lists each one that was loaded, so an edited or deleted starter record doesn't come back. To change a
starter record that is already loaded, use `update`: editing `data.json` has no effect on it.

## Add a record type

1. Add the type to `records` in the brain's `__init__.py`. Set `editable`, `key` when people know the
   record by something other than its ID, and `add`. Use `enrich` and `prepare` for values that depend
   on the edited fields.
2. In the migration that creates its table, call `track(op, "TYPE", "TABLE")` from
   `src/core/history_ddl.py`. The table needs a primary key named `id`.
3. Add an example to `tests/pg/samples.py` and to `NEW` in `tests/pg/test_record_tools.py`. The tests
   fail for a type that has no trigger or no example.
4. If the type has its own write tools, give each one a `ToolTarget` in `tool_targets`.
