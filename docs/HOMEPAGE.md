# Homepage widget

Shows Janus-Ops on a [Homepage](https://gethomepage.dev/) dashboard: hosts (total, down, with problems),
agents offline, open problems by state and by category, and the five worst problems.

Homepage does not load third-party plugins, so this uses its built-in
[`customapi`](https://gethomepage.dev/widgets/services/customapi/) widget: nothing to build.

## Setup

1. In `deploy/.env` set `JANUS_HOMEPAGE_TOKEN` to the output of `openssl rand -hex 32`, then recreate the app
   container (`make docker/run`, or `docker compose up -d janus-ops` with the published image).
2. Give the Homepage container the same value:

   ```yaml
   environment:
     HOMEPAGE_VAR_JANUS_TOKEN: <the token>
   ```

3. Copy [examples/homepage/services.yaml](../examples/homepage/services.yaml) into Homepage's `services.yaml`
   and put your console's address in place of `janus.example.lan`. Remove the blocks you do not want.

Homepage fetches the data from its server, not from your browser: it must be able to reach the console. It does
not verify TLS certificates, so the default internal certificate works.

## What the figures mean

| Field | Meaning |
|---|---|
| `hosts.total` / `ok` / `with_problems` | Inventory nodes; those without and with an open problem |
| `hosts.down` | Nodes whose host check is CRIT |
| `agents.total` / `online` / `offline` | Enrolled agents and their connection now |
| `problems.total` / `crit` / `warn` / `unknown` | Open problems, by state |
| `problems.unacknowledged` | Open problems nobody has acknowledged |
| `problems.in_downtime` | Open problems under a downtime: left out of all the other figures |
| `categories.*` | Open problems by what is checked (below) |
| `top` | The five worst: `title` ("host · check") and `state` |

Categories: `host` (host checks), `resources` (metrics, forecasts), `services` (services, processes,
PostgreSQL, Apache), `network` (HTTP, TCP, ports, SNMP, FRITZ!Box), `virtualization` (Proxmox VE),
`containers` (Docker), `backup`, `logs` (log checks, SNMP traps), `other`.

## Security

The token is read-only and opens only `/api/v1/homepage/summary`, but it is not tied to a user: the figures
cover the **whole inventory**, and `top` includes host and check names. Anyone who can see the Homepage
dashboard sees them. To revoke it, change the variable (or empty it) and recreate the container.

```bash
curl -k -H "Authorization: Bearer $TOKEN" https://janus.example.lan/api/v1/homepage/summary
```
