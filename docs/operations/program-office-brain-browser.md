# Program Office — read-only Brain browser pilot

Program Office (work.alobar.net, SilverBullet) is a view and management surface;
the Brain remains the source of truth. The user approved explicit refresh and
controlled saves/retirements on 2026-12-24. This change only provides the
read-only App Brain API needed for the first phase. It does not deploy an
adapter or define write endpoints.

## Credential and request contract

Provision a separate, random 64-lowercase-hex BROWSE_KEY through the existing
BWS-backed secret lifecycle **only** for the app-brain instance. It must differ
from all existing Brain credentials. Supply the same key only to the trusted
server-side Program Office adapter, not to a SilverBullet page, Lua script,
browser storage, URL parameter, or client bundle. Do not broaden READ_KEY:
existing consumers keep their two narrow App Brain lookup endpoints.

BROWSE_KEY supports only the exact GET paths below with the x-brain-key header.
The existing approver and contributor credentials retain their existing access;
the PMO adapter must never receive either. A browse key cannot call MCP,
governance routes, other authenticated endpoints or any write method. When
unset, the browse credential grants no access. Health retains its existing
public behavior.

| Route | Query | Response payload |
| --- | --- | --- |
| GET /api/browse/apps | Optional status: active, archived, in-progress, paused | apps |
| GET /api/browse/app | Required slug | app |
| GET /api/browse/repositories | None | repositories |
| GET /api/browse/repository | Required github_repo | repository (including landing evidence) |
| GET /api/browse/knowledge | Required app_slug; optional knowledge_type, status, limit, offset | chunks, limit, offset |

Every successful response includes an ISO 8601 UTC retrieved_at timestamp
and Cache-Control: no-store. Knowledge status defaults to approved; use proposed,
deprecated, superseded, or all explicitly for review/history. Limit defaults
to 20 and is bounded to 1–100; offset is nonnegative. Knowledge order has a
stable ID tie-breaker. A missing app returns 404 rather than suggesting that
its knowledge list is empty. Invalid filters are 422.

## Remaining work — do not claim the PMO is live until verified

- Implement an authenticated, server-side adapter using the estate's Alobar ID
  and BWS patterns. It must authorize the actual PMO operator, allow only the
  fixed browse endpoints and validated parameters, forward only the dedicated
  browse key, and deny all other operations. Do not rely solely on an unauthenticated
  private-network endpoint if any other space or service can reach it.
- Integrate a SilverBullet widget into Brains/App Brain that requests live data
  only on explicit Refresh; use in-memory client display state and safely render
  all record text as text, not executable Markdown or Lua. Provide query filters,
  drill-down, pagination, and last successful timestamp / stale error handling.
- Verify authentication and authorization from the deployed PMO, including a
  caller without access, an expired session, and a caller attempting a write.
  Confirm no credentials in page source, network responses, logs or storage.
- Confirm refresh works against current App Brain data, compare registry and
  repository results to the MCP tools, and confirm no persistent duplicate data
  store. Do not enable edit/delete controls in the pilot.
- After the pilot is accepted, reuse the adapter for Infra, Code and Open Brain,
  adding only their explicitly supported browse operations. Stage changes and
  retain governance gates in a separately reviewed write phase.

## Deployment and rollback

The unified repo auto-deploys all four Brains on a main merge. Review and pass CI
before merging. The new key is optional, so the initial deployment does not
require any credential or network change. Configure and verify only App Brain's
browse credential afterward, through approved secret management; never copy
the existing approver/contributor key to the adapter. Confirm all four instances
report the expected deployed revision. If needed, remove the browse credential
and redeploy to revoke this new grant; the original narrow READ_KEY is unchanged.
