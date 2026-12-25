<!-- code-standards:start -->
# Code Quality (code-standards layer)

Standards reference: `~/Developer/code-standards/STANDARDS.md`

## Before writing a cross-cutting pattern — query Code Brain

Before implementing a recurring cross-cutting concern (logging, error handling,
auth, notifications, API conventions, secrets, …), query **Code Brain** — the
machine source of record for our paved roads — and follow its rules:

- `get_road("<slug>")` → the decided approach + rules + exemplars, or
- `get_rules(severity="BLOCK")` → the must-follow rules.

Do **not** infer the standard from existing code; it may predate the standard.
When you decide a new cross-cutting pattern, write it back (`add_road` / `add_rule`).

## Before declaring a non-trivial change done

1. Run `make check` — full-repo lint, type-check, and tests must be green.
2. Run `/code-review` — review the diff for correctness bugs and simplification opportunities.

Both gates apply to any change that touches logic, interfaces, or configuration.
Trivial fixes (typos, comment edits) may skip `/code-review` at your discretion.

## Enforcement

A diff-scoped Stop hook enforces this automatically: it runs the linters over your
changed files when the session ends and blocks completion if new violations are
introduced. Existing baseline violations are tracked and do not block.

## Canonical example module

The authoritative pattern for this repo's style is:

the cleanest, most idiomatic existing module in this repo

When writing new code, mirror the structure, naming conventions, and documentation
style of that module.

<!-- code-standards:end -->

Host moves: follow `docs/operations/host-move.md` (registry, workspace CLAUDE.md, retired-hosts.toml).

Admin screen: `src/core/admin`, port 8001, tailnet only. See `docs/operations/admin-screen.md`.

Record tools (`find`, `add`, `update`, `delete`, `history`, `restore`), history, and adding a record
type: see `docs/operations/record-tools.md`.

## Known non-obvious invariants

- The admin app has no key check, so none of its routes may be mounted on the public app. Only
  `src/core/admin/tools.py` may use `acting_as_approver()`.
- Each brain declares `records` and `tool_targets` in its `__init__.py`. A new write tool needs a
  `ToolTarget`, or the admin log can't name its record type; a tool that takes a record out of use
  needs `removes=True`, or it runs with no confirm step.
- Open Brain's reads ignore `status`, so deprecating a thought doesn't hide it.
- Every record table needs the `keep_version` trigger, added with `track()` in its migration. Without it,
  an update or a delete there can't be undone.
- `RecordService` doesn't check who is calling. A new caller has to check `require_approver()` first, as
  `src/core/record_tools.py` does.
- Migrations that have run call the functions in `src/core/history_ddl.py`. Add a function there instead
  of changing what one creates.
- Agents and apps outside this repo call the brains, so `tests/core/public_contract.json` pins every tool
  input and route. Change it only for an intended break, and name the break in the pull request.
