# Admin screen design

Devon's decision, 2026-12-25. For how to run and reach it, see
[Admin screen operations](../../operations/admin-screen.md).

## Intent

Agents work with the brains through MCP. Devon needs a screen to see live data, approve what
waits on him, and add and delete records. It replaces `brain-gateway`.

- **Goals:** pending approvals, browse, and run a tool, for every brain, from one build.
- **Non-goals:** login, roles, a JavaScript build, and defense against an attacker on the tailnet.
- **Constraint:** the public surface on port 8000 (`/mcp`, `/api/*`) doesn't change.

## Approaches

| Approach | Trade-off | Outcome |
|---|---|---|
| Second app in the brain's own process, on its own port | Shares the engine and tools; needs a small runner | Chosen |
| Second `uvicorn` process in the container | Can't share an engine, and `start.sh` has to supervise two processes | Rejected |
| Separate app in front of the brains (`brain-gateway`) | Needs its own login and credentials | Being retired |

## Decided by Devon

- Tailscale is the only gate. Other containers on the same Docker network can reach the port.
  This is known and accepted.
- `require_approver()` gets one explicit second path, which only the admin app opens.
- Every screen is driven by the brain's registry of record types and tools.
- Every admin write is logged, so there's a trail to rebuild from.

## Builder's calls

- **Every write is a tool call.** Approve, reject, and delete run the same in-process tools as
  the generated forms, through one function that opens the approver path and writes the log.
- **Log storage is a table.** Container logs don't survive a redeploy, and every merge redeploys.
  `admin_log` holds the arguments, the outcome, and a copy of the record before a removal.
- **Deletes.** A governed record is deprecated. Open Brain's reads ignore `status`, so deleting a
  thought removes the row, through a tool that exists only on the admin app. Apps, repositories,
  roads, versions, and environments have no delete, because other records depend on some of them
  and no tool removes them.
- **Cross-site posts are refused.** A write needs an `Origin` header that matches `Host`, so a
  web page open in the same browser can't submit a form to the screen.
- **A failed admin port doesn't stop the public server.** The failure is logged as an error.
- **HTML comes from Python template strings** that escape every value. No dependency is added.
