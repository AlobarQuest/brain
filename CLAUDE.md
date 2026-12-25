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

## Known non-obvious invariants

- The admin app has no key check, so none of its routes may be mounted on the public app. Only
  `src/core/admin/tools.py` may use `acting_as_approver()`.
- Each brain declares `records` and `tool_targets` in its `__init__.py`. A new write tool needs a
  `ToolTarget`, or the admin log can't name its record type; a tool that takes a record out of use
  needs `removes=True`, or it runs with no confirm step.
- Open Brain's reads ignore `status`, so deprecating a thought doesn't hide it.
