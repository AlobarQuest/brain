# Admin screen

Each brain serves a screen for reading live data, approving or rejecting proposed records, editing and
deleting records, and running any of the brain's tools. It runs in the brain's own container on port
8001 (`ADMIN_PORT`), beside the public app on port 8000.

## Who can reach it

The screen has no login. Reaching the port is the authorization, and everything done there runs as
the approver. The following can reach it:

- Every device on the tailnet, including agents on those devices.
- Every container on the same Docker network as the brain. This is known and accepted.

A website open in the same browser can't use the screen. The screen answers only to an IP address, a
bare machine name, or a `*.ts.net` name, and refuses a write whose `Origin` header doesn't match its
own address. That stops a web page, not a program on the tailnet.

## Addresses

| Brain | Host port | Address | Secure address, on `ovh-vps1.tail70f862.ts.net` |
|---|---|---|---|
| App | 8101 | `http://ovh-vps1:8101` | port 8441 |
| Infra | 8102 | `http://ovh-vps1:8102` | port 8442 |
| Open | 8103 | `http://ovh-vps1:8103` | port 8443 |
| Code | 8104 | `http://ovh-vps1:8104` | port 8444 |

## Show the screen in the PMO

The PMO (`https://work.alobar.net`) embeds a screen in its page for that brain. It's the only site that can:
`frame-ancestors` in `src/core/admin/app.py` names it. The browser stops other PMO content from reading an
embedded screen or using its controls.

The PMO uses `https`, so it needs the secure address. To add one, run the following on the VPS:

```sh
tailscale serve --bg --https=SECURE_PORT http://127.0.0.1:HOST_PORT
```

The PMO page `Library/Brains/Admin screen` holds the code, copied from
[admin-screen-library.md](pmo/admin-screen-library.md). A brain's page calls it, for example
`${brains.adminScreen("App Brain", 8441)}`.

## Publish the port

Publishing is a production change. Ask Devon first. Each brain needs one port mapping in Coolify and
one `tailscale serve` rule on the VPS.

1. Set the Coolify application's `ports_mappings` to `127.0.0.1:HOST_PORT:8001`, for example
   `127.0.0.1:8101:8001`. The infraops tool `coolify_update_application` doesn't expose the field, so
   use Coolify's UI or `PATCH /api/v1/applications/{uuid}`.
2. Redeploy the application.
3. On the VPS, run `tailscale serve --bg --http=HOST_PORT http://127.0.0.1:HOST_PORT`. The rule is
   kept across reboots and redeploys.
4. From a tailnet device, open the address and submit a form, which proves that `tailscale serve`
   passes the `Host` header through unchanged.
5. From a device off the tailnet, confirm that `http://PUBLIC_IP:HOST_PORT` doesn't answer.

The mapping must name `127.0.0.1`. Without an address, Docker listens on every interface, and only
the host firewall keeps a screen with no login off the internet. A mapping to the tailnet address
would stop the container from starting whenever Tailscale isn't up yet, and the public app with it.

A host port mapping turns off Coolify's rolling deploys, because two containers can't hold the same
host port. Each deploy stops the old container before the new one starts, so the brain's public
address is down in between. CI's revision check waits up to 600 seconds, so it tolerates the gap.

## Edit, delete, and restore

Each record page has **Edit**, **History**, **Delete**, and **Erase for good**. A deleted record stays
on its type's **Deleted records** page for 90 days, with a button that restores it. Erasing has no undo.
For what each one keeps, see [Record tools](record-tools.md).

If a record changes while its edit form is open, saving stops and lists the fields that differ.

## The trail of writes

Every write adds a row to the brain's `admin_log` table, shown on the screen as `admin_log`. A row
holds the tool, the record type and ID, the time, the arguments, the result, and a copy of the
existing record from before the write. A row with no outcome is a write that never finished.
Embeddings aren't copied. Erasing a record empties its rows but keeps the tool, the ID, and the time.

## If the screen is down

If the admin port can't open or its app fails, the public app keeps running and the container log
has a line starting with `admin screen is DOWN`.

`/api/health` doesn't report the admin app. To check it, open `http://127.0.0.1:8001/tools` from
inside the container.

## Go back a version

Fix forward instead of reverting. An older image can't start against a database that a newer one has
migrated, because Alembic doesn't find the revision.

## Add a record type

Follow [Add a record type](record-tools.md#add-a-record-type). The lists, forms, and confirm step need no
further code.
