# Admin screen

Each brain serves a screen for reading live data, approving or rejecting proposed records, and
running any of the brain's tools. It runs in the brain's own container on port 8001 (`ADMIN_PORT`),
beside the public app on port 8000.

## Who can reach it

The screen has no login. Reaching the port is the authorization, and everything done there runs as
the approver. The following can reach it:

- Every device on the tailnet, including agents on those devices.
- Every container on the same Docker network as the brain. This is known and accepted.

A website open in the same browser can't use the screen. The screen answers only to an IP address, a
bare machine name, or a `*.ts.net` name, and refuses a write whose `Origin` header doesn't match its
own address. That stops a web page, not a program on the tailnet.

## Addresses

| Brain | Host port | Address |
|---|---|---|
| App | 8101 | `http://ovh-vps1:8101` |
| Infra | 8102 | `http://ovh-vps1:8102` |
| Open | 8103 | `http://ovh-vps1:8103` |
| Code | 8104 | `http://ovh-vps1:8104` |

## Publish the port

Publishing is a production change. Ask Devon first.

1. In each brain's Coolify application, set `ports_mappings` to `HOST_PORT:8001`, for example
   `8101:8001`. Infra Brain lesson 1095 describes the API call, because
   `coolify_update_application` doesn't expose the field.
2. Redeploy the application.
3. From a tailnet device, open the address. From a device off the tailnet, confirm that
   `http://PUBLIC_IP:HOST_PORT` times out.

The mapping listens on every host interface, over IPv4 and IPv6. The host firewall keeps it private
for both: the `DOCKER-USER` chain drops new forwarded connections from the public interface unless
they're for port 80 or 443, and the `INPUT` chain drops what isn't allowed. The OVH edge firewall
covers IPv4 only. Never open these ports in any of them.

A host port mapping turns off Coolify's rolling deploys, because two containers can't hold the same
host port. Each deploy stops the old container before the new one starts, so the brain's public
address is down in between. CI's revision check waits up to 600 seconds, so it tolerates the gap.

## Deletes

- A governed record is deprecated: the row stays, and agents stop getting it.
- A thought in Open Brain is removed for good, because that brain's reads ignore `status`.
- Apps, repositories, roads, versions, and environments have no delete.

## The trail of writes

Every write adds a row to the brain's `admin_log` table, shown on the screen as `admin_log`. A row
holds the tool, the record type and ID, the time, the arguments, the result, and a copy of the
existing record from before the write. A row with no outcome is a write that never finished.
Embeddings aren't copied. To rebuild a deleted thought, run `capture_thought` with its content.

## If the screen is down

If the admin port can't open or its app fails, the public app keeps running and the container log
has a line starting with `admin screen is DOWN`.

## Add a record type

Add it to `records` in the brain's `__init__.py`, and give each tool that writes it a `ToolTarget`
in `tool_targets`. The lists, forms, and confirm step need no further code.
