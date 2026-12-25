# Uniform record tools and history: design

Status: draft, waiting for Devon's approval.

## Intent

Devon wants to add, update, and delete data the same way in all four brains, and to be able to find
and restore what an update or a delete replaced. The four brains run one image, but each has its own
tools: Open Brain can't edit a thought, lessons can't be edited anywhere, and updates overwrite the
old text.

## Goals

- The same tools, with the same inputs, in every brain and for every record type.
- A record keeps its ID when it's updated.
- Old versions and deleted records can be found and restored for 90 days.
- A record type added later gets all of this from its entry in `records`, plus one migration line that
  adds its trigger.

## Non-goals

- Changing or removing an existing tool, tool input, tool response, or REST route.
- Making agents' existing immediate updates wait for approval.
- Undoing changes made before this ships.

## Constraints

- These callers keep working with no change on their side: Claude Code and Codex sessions, the
  claude.ai connectors, the estate dashboard (`/api/proposed`, `approve`, `reject`), the
  security-standards scanner (`/api/rules`), localops (`/api/second-key`), the retired-address check
  (`/api/environments/addresses`), and `brain-gateway` (`/api/browse/*`).
- A merge redeploys all four brains.

## Approaches

1. **Keep the record and its ID, and move old versions to a history table.** One table serves every
   record type, and references to an ID keep working. Reads need no change: a deleted row leaves the
   main table, and existing reads already filter out hidden rows. **Devon chose this one.**
2. **Create a record for each update and mark the old one superseded.** App Brain's
   `capture_knowledge` works this way. The ID changes with every edit, and unique titles, rule text,
   and slugs block an edit that keeps them.

To save the old version, there were two choices:

1. **A Postgres trigger on each table (chosen).** It catches every write, including the existing
   tools' bulk updates and cascaded deletes, and saves the old version in the same transaction.
2. **A SQLAlchemy hook.** It's easier to test, but it misses bulk updates, which App Brain uses to
   retire and supersede knowledge.

A trial on App Brain's real schema in Postgres 16 confirmed the trigger. It caught a bulk update and a
cascaded delete, and three deleted rows came back identical, including a 1,536-number embedding.

## The tools

Every brain gets these six tools:

| Tool | What it does |
|---|---|
| `find(record_type, text)` | Lists matching records with their IDs. Open Brain's existing tools don't return IDs, so an agent can't name a thought without it. |
| `add(record_type, fields)` | Adds a record through the brain's existing add code, so the same checks apply. |
| `update(record_type, id, fields)` | Changes only the fields named. The ID stays the same. |
| `delete(record_type, id)` | Takes the record out of use. |
| `history(record_type, id)` | Lists old versions. Without an ID, it lists deleted records. |
| `restore(record_type, id, version)` | Brings back an old version or a deleted record. |

Each type's entry in `records` declares its editable fields, its natural key, its existing add tool, and
an optional function that checks and completes a write. The tools, the admin screen, and the tests all
read that entry. The function is where a type keeps its own rules: `set_environment` moves the old
addresses into `previous`, for example, and `update` on an environment must do the same.

`add` works as follows for each type:

| Type | What `add` runs |
|---|---|
| Infra: rule, lesson | `add_rule`, `add_lesson` |
| Infra: version | `add_version`, and refuses a package that exists, which `add_version` alone overwrites |
| Infra: environment | `set_environment`, and refuses a role that exists |
| Infra: combo | A plain insert, because no tool exists. Governed like a lesson. |
| Code: road, rule, lesson, exemplar | `add_road`, `add_rule`, `add_lesson`, `add_exemplar` |
| App: knowledge | `capture_knowledge`, without `supersedes_id` |
| App: app | `onboard_app`, and refuses a slug that exists |
| App: repository | `record_default_branch_landing`, and refuses a repository that exists |
| Open: thought | `capture_thought`, and also returns the ID |

`id` also accepts the record's natural key: an app or road slug, a package name, an environment role,
a combo name, or a repository. An unknown or read-only field returns an error that lists the fields
that can be set. `status` and `authority` can't be set: `approve`, `reject`, and `deprecate` change the
status, and no tool changes the authority today.

`find` returns proposed and hidden records too, each with its status, because a hidden record can still
hold a title that an update needs.

### Who can do what

| Caller | `add` | `update` and `delete` | `restore` |
|---|---|---|---|
| Approver key, or the admin screen | As the existing add tools | At once | At once |
| Contributor key | As the existing add tools | Waits for approval | Refused |

Any key that can call a brain's MCP tools can use `find` and `history`.

**Open question for Devon:** most Claude Code sessions hold the approver key, so for them nothing waits.
Only the contributor keys wait, and those exist for App, Infra, and Code Brain. This design applies an
approver-key `delete` at once, because it can be undone for 90 days. The alternative is that every
`delete` through MCP waits, and only the admin screen deletes at once.

### What an update does

- The record keeps its status. An update never hides a live record.
- A retired address is refused unless the caller passes `allow_retired`, as `update_rule` does today.
- A machine check that duplicates another approved rule's check is refused as `duplicate`.
- An approver can raise a rule to BLOCK, or a lesson to CRITICAL, at once.
- App Brain knowledge and Open Brain thoughts get a rebuilt embedding and metadata when their text
  changes. If OpenRouter fails, nothing is saved.
- App Brain knowledge also gets a new `content_hash`, which duplicate detection reads.
- A title, slug, rule text, or knowledge text already in use returns `duplicate` and the other record's ID.
- A slug that other records refer to can't be changed.

### What a delete does

- The row leaves the main table, so no read or search returns it, and its title can be used again.
- Deleting an app also deletes its knowledge. Restoring the app restores that knowledge.
- Deleting a road that still has rules, lessons, or exemplars is refused, with a count of each.
- The existing `deprecate`, `delete_rule`, `retire_rule`, and `delete_knowledge` tools keep hiding a
  record without removing it. Hidden records aren't purged.

### What a restore does

- `version` is the number that `history` shows for an entry. It isn't the governance `version` column,
  which no code updates.
- Restoring an old version of a live record brings back its editable fields. Its status and approval
  details don't change, so a restore can't approve or hide anything.
- Restoring a deleted record puts it back with its ID, status, and embedding. Without a `version`, it
  uses the last one.
- If another record now uses the title or slug, it returns `duplicate` and changes nothing.
- It runs the retired-address check, and refuses unless the caller passes `allow_retired`.

## Changes that wait for approval

A contributor's update or delete is saved in a `pending_changes` table, and the live record doesn't
change. A proposed update shows only the fields that change. It appears in `/api/proposed` with the record type `change`, its own ID, and a summary of the
old and new text. The estate dashboard can then approve or reject it with no code change, except as
noted next.

Approving applies the change, and builds any new embedding at that point. If OpenRouter fails, the
change stays pending and the live record doesn't change. If the record changed after the proposal,
approving returns `conflict_unacknowledged` until the reviewer acknowledges it. The admin screen can
acknowledge it. The estate dashboard can't: it offers that checkbox only for `duplicate` conflicts.

`/api/proposed` cuts a summary at 500 characters. A longer change starts its summary with a note to review
it on the admin screen, which shows the full text.
 Open Brain gains `approve`, `reject`, and
`/api/proposed` for these changes; `capture_thought` still saves at once.

## History

Each brain gets a `record_history` table: record type, ID, operation, time, transaction, who, and the
full old row.

- **Who** is one of `approver key`, `contributor key`, `admin screen`, or `system`. It can't tell Devon
  from an agent that holds the approver key. The key middleware sets it for every MCP call and REST
  route, and the admin app sets its own. The session factory passes it to Postgres at the start of each
  transaction, so existing tools need no change.
- An update that changes only bookkeeping fields, such as `updated_at` or onboarding status, saves
  nothing.
- A daily job in the public app purges versions 90 days after they were replaced or deleted.
  `HISTORY_DAYS` sets the period.
- A restore is itself a change, so it can be undone.
- 90 days is how long a record can be restored, not a promise that every copy is gone. `admin_log` keeps
  its copies, because it's the long-term trail of writes made on the admin screen.
- For a secret or private text captured by mistake, the admin screen has **Erase for good**. It removes
  the record, its history, its pending changes, and its text in `admin_log`. It has no undo, and agents
  don't get it.

## Starter data

Infra and Code Brain load starter records at each start, matched by name or text. A retitled or purged
starter record would come back. A `seeded` table lists each starter record loaded once, and the loader
skips anything listed. New starter records still load. The first start lists all the starter records
that exist in the files at that point.

## Admin screen

- Each record page gets **Edit**, **Delete**, and **History**, with a form field for each editable
  field.
- The pending page shows a change as old and new text.
- **Erase for good** replaces the admin-only `delete_permanently` tool. Deleting a thought becomes
  recoverable.
- `admin_log` doesn't change.

## Database changes

One migration for each brain adds the three tables and the triggers. In App Brain, it also:

- Drops the foreign key on `supersedes_id`, and keeps the column. The trial showed that the key blocks
  deleting a chunk that a newer one replaced. It's the only self-reference in any production database,
  although the models declare more.
- Corrects the four deprecated chunks still marked active, which block capturing the same text again.

After the migration, an older image can't start, so fix forward.

## What callers can notice

- Six more tools in each brain, visible to sessions that start after the deploy.
- `/api/proposed` can hold records of type `change`.
- A record removed with `delete` is gone from `include_retired` and `include_proposed` reads too.

## Testing

- CI gets a Postgres service, and the tests build each schema with Alembic, because the triggers exist
  only in the migrations.
- One test runs add, update, history, delete, and restore for every type in every brain's `records`,
  and fails if a type has no trigger.
- A snapshot of every existing tool's inputs and every REST route, taken from `main`, fails the build
  if one changes.
- The estate dashboard's own request and response checks run against a pending change.

## Left to the builder

- Field names, error wording, and form layout.
- How to split the work into pull requests. Use few: once the admin ports are published, each merge
  takes every brain offline briefly.
