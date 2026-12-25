---
name: brain
tier: active
status: active
purpose: Unified knowledge platform serving app-brain, infra-brain, open-brain, and
  code-brain (the portfolio-wide code-pattern registry) behind one MCP/API.
version: n/a
version_source: none
updated: '2026-06-30'
foundation: true
foundation_contract: 1
applicable_standards:
  project: '1.0'
  security: '1.0'
  code: '1.2'
  infra: null
required_checks:
- id: quality
  executor: github-actions:quality.yml
- id: ci
  executor: github-actions:ci.yml
coolify_resources:
- brain-app
- brain-code
- brain-infra
- brain-open
- brain-app-db
- brain-code-db
- brain-infra-db
- brain-open-db
- aymdec0jxuaw2slzcs6nhdmp
- svbkhx455u1fdvev0k840vse
- m10p29dq7aahed7ssi06fnwu
- abvedgcsk6a8a2cva5n87jw4
- x1rt6fvevdzmkp34a8wprl76
- wvnxvjhsblyiosiddnvaghmp
- dt6exe82vfmc41cg8sx64q4a
- jsvdokywdnwhxxszrq5xavuk
delivery_profile: dependency-update
---

## Backlog

- [x] (P1) Restore the broken Quality workflow contract: add a real `make check`, install/pin ruff and pyright in CI, select the project Python 3.12 environment deterministically, include greenlet for async SQLAlchemy tests, format/fix the repository, and replace the historical global lint baseline with explicit narrow exceptions for generated migrations, long MCP docstrings/seed data, and dynamic SQLAlchemy/FastMCP typing categories. Quality now runs ruff + format + pyright + 210 tests and is green locally. — resolved 2026-07-04

- [x] (P1) BEFORE issuing the contributor MCP key to any real agent: gate the destructive/de-escalation governance tools behind require_approver — delete_rule/retire_rule/delete_knowledge, capture_knowledge(supersedes_id=…), and update_rule of an authority='required' record. Today these are contributor-reachable (accepted risk, audit-log-compensated, contributor key unset). Ref spec §5.6. Provenance: WS-1.4 Fable final review #5. — added 2026-07-03. **CLOSED 2026-07-04: PR #19 merged, Fable adversarial review confirmed all five gates sound (no bypass), CI green, all four brains (infra/open/app/code) redeployed and healthy post-merge.**
- [x] (P1) `onboard_app` now requires the approver key before validation, database access, or background scheduling, covering both direct approved-record creation and `replace_existing` de-escalation. A regression test proves an unapproved caller cannot reach the write path. Provenance: Fable adversarial review of WS-2.4's approver-gate PR. — added/resolved 2026-07-04
- [ ] (P3) Surface owner/version/conflict_note in the governance read-tool result dicts (spec §8 literal text lists them; currently only status/authority/applicability/conflict are surfaced, uniformly across infra/code/app) — or amend §8 to match. Provenance: WS-1.4 final review. — added 2026-07-03
- [ ] (P3) app search_knowledge semantic path governance-filters via a Python post-filter over pgvector results (3× over-fetch); can under-return `limit` when >2/3 of ranked candidates are non-approved. No leak. Honest fix = governance-aware plpgsql match function. Provenance: WS-1.4 final review. — added 2026-07-03
- [ ] (P3) Add a state-machine guard to approve/reject/deprecate (e.g. approve only from proposed) to prevent fat-finger resurrection of deprecated/superseded records; get_combo (infra) has no status filter / omits governance fields (combos seed-only, latent); app migration doesn't backfill historical supersession (old inactive chunks land deprecated w/ superseded_by_id NULL). Provenance: WS-1.4 final review minors. — added 2026-07-03
- [ ] (P2) Rotate brain secret values (MCP keys re-key the claude.ai connectors; PG passwords need the safe create→deploy→verify→revoke lane) once the WS-0.7 rotation class exists — added 2026-07-02
- [x] (P2) OpenRouter metadata is normalized before persistence in both app and open brains. Required keys, list element types, cardinality, thought type enum, and date shape are enforced; malformed-but-valid JSON degrades to complete safe defaults and unknown fields are dropped. Regression tests cover both brains. Provenance: Codex review 2026-03-24 finding #5. — added 2026-06-27; resolved 2026-07-04
- [ ] (P2) Make the app-brain ← Coolify producer sync write for real: after a couple nights of clean 03:00 dry-run diffs in ~/Library/Logs/infra-drift.log, set APPBRAIN_SYNC_APPLY=1 in ~/.config/infra-drift/env. (PR #28 wired it as a guarded pre-step in drift-audit.sh; runs dry-run only until this flag is flipped.) — added 2026-06-27
- [ ] (P3) Correct app-brain's deployment_url for brain-app from the stale Supabase URL to https://app-brain.devonwatkins.com, so the producer sync can map it (currently brain-app lands in the unmapped list every run). — added 2026-06-27
- [ ] (P3) Decide whether to guard the app-brain producer sync against the dev-Coolify-down env-strip edge case: the merged brain script treats Coolify as authoritative and replaces an app's environments, so if dev Coolify is unreachable at run time AND an app has a dev env recorded, --apply could strip it. Moot today (no app-brain app has a dev env); revisit before/after enabling --apply if any app gains a dev environment. — added 2026-06-27
- [x] (P2) Wire all four brains (app/infra/open/code) to the BWS-accepted secret-handling pattern instead of plain Coolify env values. Today every brain reads MCP_ACCESS_KEY/POSTGRES_PASSWORD (and OPENROUTER_API_KEY for app/open) directly from Coolify env, and the .bws-secrets.toml UUIDs are all unfilled 0000…0001/0002 placeholders ("filled at cutover", never done). Create the real BWS secrets, fill the manifest UUIDs, wire Coolify->BWS injection (or runtime fetch per build-agent-secrets.md), and rotate the existing values as part of the move. Portfolio-wide: do all four or none for consistency. — added 2026-06-30
- [x] (P2) Onboard to code-standards (foundation matrix red: code.not-onboarded) — added 2026-07-02
- [x] (P2) Add [tool.ruff] extend-exclude = ["*.md"] per code-standards ADR-0009. Predicted 2026-08-13 in the ruff-0.16 spec ('the pattern bites in four more') and never tracked; brain#33 (ruff 0.15.21 to 0.16.0) is red on it now — 2 markdown files would be reformatted, make check exits 1, and the bump cannot land until main carries the exclusion. Same one-line fix the other eight repos took. — added 2026-08-17; resolved: pyproject.toml carries the exclusion and main runs ruff 0.17.1 — ticked 2026-11-06
- [ ] (P3) Add a CI step that imports the app inside the built image before the deploy job (for example: docker run the pushed image with python -c 'import src.core.app' plus each src.brains.<type> module). CI's tests run with requirements-dev.txt, which installs greenlet directly, while the image installs requirements.txt only; so the SQLAlchemy 2.1.1 bump (#79) passed tests and its image crashed at import on all four brains (fixed in #84). An in-image import catches a runtime dependency that only the test environment has, before deploy. — added 2026-10-03
- [x] (P2) Provision the App Brain CONTRIBUTOR_KEY so propose-only agents such as SDS HQ can capture App Brain knowledge as proposed without the approver key. update_app and record_default_branch_landing require the approver key (#120). APP_BRAIN_CONTRIBUTOR_KEY (BWS f763d0e1-cff4-483f-a0e5-b4fa0138b79a, project "Brains - Contributor") is set as CONTRIBUTOR_KEY on app-brain. Verified live: a contributor capture with auto_approve=True lands as proposed, and both gated tools refuse the contributor key. Provenance: SDS HQ interactive session 2026-11-06. — added 2026-11-06; resolved 2026-11-06
- [x] (P3) Code Brain: add an approver-only update_rule (reason/check/examples) — rule text is unique, so a rejected rule can't be re-added corrected; rule #68's reason holds a stray tool-call markup paste and its check is null. Fix #68 once the tool exists. — added 2026-11-07; resolved 2026-12-25 by the shared `update` tool (rule #68 itself still needs the fix)
- [ ] (P2) Environment roles: Infra Brain registry of prod-vps/dev-coolify/etc. plus a retired-address guard on brain writes, so a host move changes one place. Design (approved 2026-11-07, PR #124): docs/superpowers/specs/2026-11-07-environment-roles-design.md — added 2026-11-07 Plan: docs/superpowers/plans/2026-11-07-environment-roles.md
- [ ] (P2) Decide whether a retired address in a REST proposal (POST /api/proposals/* in Infra and Code Brain) should set conflict_kind=retired_address, so approving it needs acknowledge_conflict like an MCP hold. Today those routes only return a hint, so a contributor-proposed record naming a retired host can be approved without acknowledgement. Spec follow-up from PR #125. — added 2026-11-07
- [ ] (P3) Code Brain rule #68: use `update` to clean the pasted markup out of its reason and set its check. — added 2026-12-25
- [ ] (P3) Code Brain seed: skip a new starter rule whose road was deleted; today the foreign key would stop the container from starting. — added 2026-12-25
- [ ] (P3) Guard Infra Brain add_version and update_version (reason, confirmed_in) with the retired-address guard. They aren't on the environment-roles design's write-path list, so a retired host address in a version reason goes unflagged. From PR #125 review. — added 2026-11-07
- [ ] (P3) Fix pre-existing aiosqlite engine leaks in tests/core/test_governance.py: under python -X dev they emit 15 ResourceWarnings (connection deleted before being closed), also on main. Dispose engines in fixture teardown, as tests/brains/test_infra_guard.py does since PR #125. — added 2026-11-07
- [ ] (P3) Update GitHub Actions to current majors (checkout@v4, setup-python@v5, and setup-node@v4 still in use). — added 2026-11-07
- [ ] (P1) Rotate the app-brain and open-brain MCP access keys: both were exposed in a Claude session transcript on 2026-11-19, when a localops session printed ~/.gemini/settings.json, the uninstalled Gemini CLI's config, which carries each key in its MCP server URL. Rotating re-keys the claude.ai connectors (see the brain-secret rotation item). After rotation, delete ~/.gemini/settings.json; it also runs both servers through an unpinned npx mcp-remote. — added 2026-11-20
