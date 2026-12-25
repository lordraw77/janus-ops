<div align="center">

<img src="res/logos/janus-ops-logo-512.png" alt="Janus-Ops logo" width="200" />

# Janus-Ops

**One portal for your whole infrastructure lifecycle.**<br/>
Monitoring · Containers · Virtualization · SSH · Automation · AI troubleshooting — in a single pane of glass.

**[Website](https://lordraw77.github.io/janus-ops/)** · **[Docker Hub](https://hub.docker.com/r/lordraw/janus-ops)** · **[Roadmap](docs/PLAN.md)**

![Status](https://img.shields.io/badge/status-pre--1.0%20(0.24)-F59E0B?style=flat-square)
![Backend](https://img.shields.io/badge/backend-FastAPI%20%C2%B7%20Python%203.12-10B981?style=flat-square)
![Frontend](https://img.shields.io/badge/frontend-Next.js%20%C2%B7%20TypeScript-22D3EE?style=flat-square)
![Agent](https://img.shields.io/badge/agent-Go%20static%20binary-818CF8?style=flat-square)
![DB](https://img.shields.io/badge/db-PostgreSQL%20%2B%20TimescaleDB-334155?style=flat-square)
![License](https://img.shields.io/badge/license-Apache--2.0-F1F5F9?style=flat-square)

</div>

---

## Why Janus-Ops

Operating a real-world infrastructure usually means juggling half a dozen tools:
**Checkmk** for monitoring, **Portainer / Dockhand** for containers, the **Proxmox VE** web UI,
**MobaXterm / Termius** for SSH, and a terminal for **Ansible**. Every jump costs context.

Janus-Ops — named after the two-faced Roman god of gateways and transitions — puts **one central
inventory** at the core and plugs decoupled modules around it. Every host is defined once; its
capabilities (agent, SSH target, Docker host, Proxmox node, SNMP device) light up the matching tools.

It is designed from day one for **segmented, air-gapped and proxy-restricted networks**: the
`janus-agent` is a zero-dependency Go binary that only opens **outbound** connections on `443`.

## Core capabilities

| Module | What it does | Inspired by |
|---|---|---|
| 👁️ **Observability & Alerting** | High-frequency metrics with charts from 5 minutes to 90 days, auto service discovery, `OK/WARN/CRIT/UNKNOWN` with hysteresis, ack, downtimes, flapping detection, parent/child dependencies, SNMP checks, templates and v2c traps with MIB names, notification routing | Checkmk |
| 🐳 **Container & Stack Manager** | Multi-host Docker management through the agent tunnel, live logs/stats, exec shell, Compose stacks with GitOps, prune & image update checks | Dockhand / Portainer |
| 🛡️ **Virtualization** | Proxmox VE clusters: quorum, nodes, storage, VM/LXC lifecycle, snapshots, migration, console, backup & replication audit; **deploy a VM from a cloud image** (node suggested by load, Ceph datastores, cloud-init profiles for sudo, proxy, DNS, CA) | Proxmox VE UI |
| 🔑 **SSH Bastion** | Web terminal (xterm.js), credential vault, SFTP browser, multi-tab & broadcast, snippet library, transparent ProxyJump / agent tunnel | MobaXterm / Termius |
| ⚡ **Automation Hub** | Ansible playbooks with dynamic inventory from the DB, surveys, live output; visual event-driven workflow builder with management steps (restart a service, container or Proxmox guest, check a process, HTTP or port, wait, retry, approvals decided in the console or on Telegram) | AWX / n8n |
| 🤖 **Janus AI Copilot** | One-click RCA on failing services (logs + metrics + audit trail), contextual IaC generation, a second opinion, **human-approved** action plans. Looks at the node itself through MCP tools, knows which hypervisor a VM runs on and the traps it sent; any OpenAI-compatible provider, with **fallback routes** | — |
| 💬 **Operate** | A chat in which you pick servers and say what to do (“change the NTP server”): the AI looks, changes the minimum, verifies and reports, with every call listed and audited | — |
| 📥 **Backup & restore** | Export the whole configuration (hosts, checks, notifications, workflows, AI providers…) to one file, secrets encrypted with a passphrase, and import it back with a preview first | — |
| 🗄️ **Archive & retention** | Recorded SSH sessions and Operate chats move to a searchable archive after X days and are deleted after Y (defaults 1 and 30), unless marked *keep* | — |

Cross-cutting: unified inventory, encrypted secret vault, LDAP-backed login with TOTP and RBAC
(Admin / Operator / Auditor), immutable audit log with optional terminal session recording,
global command palette (`Ctrl+K`), a grouped and collapsible menu, an in-app **Guide** with screenshots of every feature (also published as the [project wiki](https://github.com/lordraw77/janus-ops/wiki)), and tables you can sort and
filter by host and group.

## Quick start

Requirements: Docker with Compose v2, `make`, a Linux host. From a clone of this repository:

```bash
make env          # creates deploy/.env with random secrets; on upgrades adds only new ones
make configure    # optional: terminal menu that writes the rest of deploy/.env
make docker/run   # builds the image and starts proxy, app, setup, TimescaleDB, lldap
```

Open **https://localhost/**. The certificate comes from Caddy's local CA (`JANUS_TLS=internal`),
so the browser warns until you trust it or configure a real domain. Readiness check:

```bash
curl -k https://localhost/api/v1/ready
```

Stop with `make docker/stop`; data volumes are kept. All variables are documented in
[deploy/.env.example](deploy/.env.example). To run the published image without cloning the
repository, see the [Docker Hub overview](docs/dockerhub/OVERVIEW.md).

### Configure with the terminal menu

[scripts/configure.sh](scripts/configure.sh) (`make configure`) asks for the address and TLS, the image
version, the directory (included lldap or your LDAP / AD), single sign-on, the optional services
(compose profiles), the secret manager, agents and the AI endpoint. It writes `deploy/.env`, including
`COMPOSE_FILE` and `COMPOSE_PROFILES`, so that `cd deploy && docker compose up -d` starts what you
chose (`make docker/run` reads the overlays too). It starts nothing itself. On an existing `.env` the
current values are the defaults, secrets are never regenerated, unknown lines are kept and the previous
file is saved as `.env.bak-<date>`. It needs bash 4+, and uses `whiptail` or `dialog` when present
(`--text` for plain prompts, `--dir` for a copy of `deploy/`).

### First sign-in

`make env` generates an **initial administrator**: user `janus-admin`, password in
`deploy/.env` (`JANUS_ADMIN_PASSWORD`). At first start the `setup` job creates it in the
directory. It is created only if missing: change its password later from the UI, `.env` will not
overwrite it. Sign in at https://localhost/login/.

### Users, roles and permissions

Users sign in with **username and password from the LDAP directory** (lldap, in the stack). Admins
manage everything from **Users & roles** in the UI: create users, set passwords, assign roles,
disable access, reset two-factor authentication, delete.

**Single sign-on with OpenID Connect** can sit next to LDAP (Keycloak, Authentik, Entra ID, Okta, Google…).
Register a confidential client at the provider with the redirect URL
`https://<console>/api/v1/auth/oidc/callback`, then set in `deploy/.env`:

```bash
JANUS_OIDC_ISSUER=https://idp.example.com/realms/ops      # its /.well-known/openid-configuration is used
JANUS_OIDC_CLIENT_ID=janus-ops
JANUS_OIDC_CLIENT_SECRET=...                              # empty = public client (PKCE only)
JANUS_OIDC_REDIRECT_URL=https://janus.example.com/api/v1/auth/oidc/callback
JANUS_OIDC_SCOPES="openid profile email"                  # add `groups` if your provider needs it
JANUS_OIDC_GROUPS_CLAIM=groups                            # group names, matched to the roles' LDAP group
JANUS_OIDC_USERNAME_CLAIM=preferred_username
JANUS_OIDC_LABEL="Company SSO"                            # the button on the sign-in page
```

The provider must send the user's groups in the id_token or from userinfo; a group named like a role's group
(`janus-admins`, `janus-operators`, …; Keycloak's `/path` prefix is ignored) gives that role, read at each sign-in.
Authorization code flow with PKCE (S256), state and nonce; the id_token is checked against the provider's keys
(asymmetric algorithms only), issuer, audience and expiry. Accounts are tied to the provider's subject, never to the
name: a provider user whose name belongs to an LDAP or break-glass account is refused (`account_conflict`). Janus-Ops
TOTP, when a user enabled it, is still asked after SSO. Users & roles lists them as **SSO**: they can be disabled and
their 2FA reset; name, e-mail and roles stay with the provider. Signing out ends the Janus-Ops session only.

Each **role** is mapped to an LDAP group and has a set of **permissions**; users with several roles
get the union. The built-in roles:

| Role | LDAP group | Default permissions |
|---|---|---|
| admin | `janus-admins` | all (fixed) |
| operator | `janus-operators` | `inventory.read`, `inventory.manage`, `ssh.connect`, `sftp.transfer`, `agents.manage`, `monitoring.manage`, `containers.manage`, `containers.exec` |
| auditor | `janus-auditors` | `audit.read`, `users.read`, `inventory.read` |

| Permission | Allows |
|---|---|
| `audit.read` | view the audit log and verify its hash chain |
| `users.read` | view users, roles and permissions |
| `users.manage` | create, edit, disable and delete users; reset passwords and 2FA |
| `roles.manage` | create and delete roles; change their permissions and LDAP group |
| `inventory.read` | view nodes, tags, groups and credential names (never secrets) |
| `inventory.manage` | create, edit and delete nodes, tags, groups and capabilities |
| `credentials.manage` | create, replace and delete vault credentials |
| `config.export` | export the configuration as a file (with secrets it also needs `credentials.reveal`; admin has it by default) |
| `config.import` | import a configuration file, preview first (its credentials part also needs `credentials.manage`) |
| `credentials.reveal` | show a stored secret in clear (every view is audited; admin has it by default) |
| `ssh.connect` | open web SSH terminals on nodes with the SSH capability |
| `sftp.transfer` | browse, download, upload, rename and delete files on nodes over SFTP |
| `snippets.manage` | create, edit and delete shared command snippets |
| `agents.manage` | install, revoke and uninstall the Janus agent on nodes (it runs as root) |
| `monitoring.manage` | create and change checks, schedule downtimes, acknowledge problems |
| `notifications.manage` | configure notification channels (with their secrets) and rules (admin by default) |
| `containers.manage` | start, stop, restart, remove containers and Compose stacks |
| `containers.exec` | open shells inside containers |

Who can read the audit log is therefore a checkbox in the roles table. Admins can create custom
roles (the LDAP group is created for them). Permission changes apply immediately, also to
signed-in users; role membership is read at sign-in. Only admins can grant the admin role or
change administrators, and nobody can delete, disable or demote themselves.

Behind the scenes Janus-Ops uses two lldap service accounts created by the `ldap-init` job:
`janus-svc` (read-only, sign-in lookups) and `janus-manager` (`lldap_admin`, user administration).
The lldap admin UI stays available on `127.0.0.1:17170` for advanced directory work.

Sessions last 8 hours and end after 1 hour of inactivity (`JANUS_SESSION_TTL_S`,
`JANUS_SESSION_IDLE_S`). After 5 failed attempts a username is locked for 15 minutes. Every
sign-in, failure, sign-out and administrative change is written to the audit log.

### Inventory and credential vault

**Inventory** holds every host once: name, IP or FQDN, environment (`prod`, `staging`, `lab`,
`dmz`), tags, groups (with Ansible variables) and an optional *parent* it depends on (a switch, a
Proxmox host: used later to suppress the alerts of its children). Each node enables the
**capabilities** that apply: SSH target (port, user, jump host), Janus agent, Proxmox node, Docker
host (via agent or SSH), SNMP device. A capability that needs to log in points to a credential of
the right type.

**Credentials** are stored in the vault: SSH keys (OpenSSH or PEM, with passphrase), passwords,
Proxmox API tokens or user + password (`root@pam`, `admin@pve`), registry and SNMP secrets. Each secret is encrypted with its own key, which is
itself encrypted with `JANUS_SECRET_KEY` (envelope encryption, AES-256-GCM). Secrets are
**write-only**: no page or API returns them, and they never reach the browser or the audit log.
SSH keys show their type and SHA-256 fingerprint (same as `ssh-keygen -l`). A credential used by
a node cannot be deleted.
A user with the `credentials.reveal` permission gets a **Show** button on each credential: the secret opens for 30
seconds (with Copy), every view is written to the audit log before the secret is returned and the answer is never
cached. It is the only exception to "write-only", and off for everybody but admins until you grant it.
The master key, or the secrets themselves, can live in an external secret manager such as OpenBao or HashiCorp Vault
(see [docs/OPENBAO.md](docs/OPENBAO.md)).

### SSH bastion

Open a terminal on any node with the SSH capability from **SSH Bastion** or the **SSH** button in
the inventory. The browser runs xterm.js over a WebSocket; Janus-Ops opens the SSH connection with
the credential from the vault, so **keys and passwords never reach the browser**. Several
terminals can be open in tabs; a jump host configured on the node is used automatically.

- **Host keys are pinned on first use**: the server key is fetched *before* authenticating and
  stored (ED25519 preferred, same fingerprint as `ssh-keygen -l`). If it changes, the connection is
  refused and no credential is sent, until an operator resets the pin in the *Host keys* tab.
- **Sessions are recorded** (output only, asciicast v2, on the `recordings` volume) and can be
  replayed from *Recorded sessions*. Everyone sees their own sessions; users with `audit.read`
  see and replay all of them. Set `JANUS_RECORDINGS_DIR=` (empty) to disable recording.
- Start, end (duration, reason) and failures of each session are in the audit log. Terminals
  close after 30 minutes without input (`JANUS_TERMINAL_IDLE_S`) and as soon as the user's
  Janus-Ops session ends (sign-out, disabled account, permission removed).
- **Files** (`sftp.transfer`): browse a node over SFTP, download, upload (drag and drop),
  rename, create folders, delete files and empty folders. Uploads go to a temporary name and are
  renamed when complete, and never overwrite unless asked. Every transfer and change is in the
  audit log with its path. Limit: `JANUS_SFTP_MAX_UPLOAD_MB` (1024).
- **Broadcast**: type into several terminals at once; the terminals that receive keystrokes are
  checked and highlighted.
- **Snippets**: personal command snippets, plus shared ones managed with `snippets.manage`.
  The server types them (one line, one Enter), so the audit log records exactly what was sent to
  which node.

### Agent and NOC dashboard

`janus-agent` is a static Go binary (Linux amd64/arm64, systemd) that sends telemetry every
10 seconds: CPU, load, memory and swap, disk I/O, file systems, external volumes (mounted or not), network, uptime, failed systemd
units, listening ports and top processes. It only connects **out** to the server over HTTPS
(port 443, through an HTTP(S) proxy if configured) and opens no port.

1. In **Inventory**, give the node an *SSH* capability (root, or a user with passwordless `sudo`)
   and the *Janus agent* capability.
2. Open the node (click its name) and press **Install via SSH**. Janus-Ops copies the agent, writes
   `/etc/janus-agent/config.yaml` (0600) with a one-time enrollment token and starts the
   `janus-agent` service; the node is online within seconds.
3. On first connection the agent registers an ed25519 key generated on the node; the token is
   then deleted. **Revoke** refuses the key, **Uninstall** removes everything over SSH,
   **Reinstall** upgrades the binary to the server's version.

While the server is unreachable the agent keeps up to 24 hours of samples on disk and sends them
when it reconnects. Agents connect to the URL used in the browser (or `JANUS_AGENT_SERVER_URL`)
and trust Caddy's internal CA, which the proxy container publishes: with `JANUS_TLS=internal`,
**`JANUS_DOMAIN` must be the host name or IP the agents use**, so that the certificate matches.

The **Dashboard** shows a host-health hexagon, a card per node (CPU, RAM, disk, CPU sparkline; ordered by name,
by load or by dragging, and shrinkable to two lines) and the items needing attention (a scrolling list) (agent offline, file system ≥ 85 %, memory ≥ 90 %, failed units).
Thresholds are fixed until the alerting engine (F3). Each node page has charts over 1 h – 7 days.
Protocol: [proto/agent-protocol.md](proto/agent-protocol.md).

### AI providers, routes and Operate

**Settings → AI providers**: **Add provider** is a gallery of the supported providers with their address already
filled in; you can add as many as you like, even two of the same kind (two accounts). Every provider has **Use this**
next to its tested models: that model becomes the first choice of the `default` route and what answered before stays
behind it as fallback. In **Settings → AI models & tools**, two lists (**Main model**, **Second-opinion model**) offer
the tested models of your providers; the choice is saved as the first entry of the `default` / `review` route.

**Settings → AI providers** holds every provider you have a key for (Groq, OpenRouter, NVIDIA, Cloudflare,
Mistral, Cerebras, Hugging Face, Gemini, Ollama, a local engine, any OpenAI-compatible endpoint). A provider can
have several keys (sealed in the vault), its models are read from it (or added by name) and **Test** checks that a
model answers and calls tools. **Routes and fallback** are ordered lists of models: the first one that works answers,
and when it fails (limit reached, outage, timeout, bad key, model gone) the next one does, while the failing one
rests. `default` serves the Copilot, Operate and the code generator, `review` the second opinion. Health and usage
(calls, fallbacks, tokens, latency) are on the same page. Until a route has a model, the single endpoint of
`JANUS_AI_*` keeps answering. `janus-ops ai-import-providers --env-file FILE` creates the providers from API keys you
already have. Details: [docs/AI_PROVIDERS.md](docs/AI_PROVIDERS.md).

**Copilot tools (MCP).** With `deploy/compose.mcp.yaml` the backend starts the published `lordraw/linux-mcp` and
`lordraw/proxmox-mcp` images with `docker run -i` (stdio) on the host's Docker, configured from the inventory (SSH
nodes and their credentials, Proxmox nodes), and the Copilot can look at the node while it diagnoses. Read tools are
always offered; operational tools (restart a service, power a VM, run a command) need the new permission
**`ai.operate`** (the admin role has it), the global switch in **Settings → AI models & tools**, and an environment that
is not set to *action plan only*. Every call is recorded and audited. Plan and safeguards: [docs/MCP_PLAN.md](docs/MCP_PLAN.md).

**Operate** is a page of its own: pick up to ten servers, choose a route or a model, and write what you want done. The
assistant looks first, changes the minimum, checks the result and reports per server; it asks before anything that could
cut access or lose data. Chats can be renamed, archived and deleted.

### Archive and retention

Recorded SSH sessions and Operate chats are looked after in two steps, counted in days from when they ended: after **X**
days (default 1) they move to the **Archive** page, after **Y** days (default 30) they are deleted, recording file
included. Both are set on that page (`archive.manage`). The Archive lists the two kinds on separate tabs with search (the
recorded output too), filters by host, group, keep and date, sortable columns, replay or view, and bulk delete or
**keep** (an item marked *keep* is never deleted). Viewing needs `archive.read`.

### Windows agent

`janus-agent` also runs as a **Windows service** (`JanusAgent`, with recovery actions): metrics (CPU, memory, file
systems, network, uptime, processes), the same outbound-only connection and one-time enrollment. On the node page, **Install
on Windows** gives a PowerShell one-liner that pins the server's CA. Signed updates work on Windows too (separate `windows-amd64` signature), and so does the shell (ConPTY, opt-in at install).

### Alerting

Each node page lists its **checks**: agent connectivity (created when the agent enrolls), metric
thresholds (CPU, memory, any file system or series, optionally averaged), failed systemd units,
listening ports, TCP or HTTP(S) probes run by the server (no agent needed), and service probes: PostgreSQL, Apache,
Proxmox (including whether a given VM is running) and the state of a Docker Compose stack. **Suggested checks**
proposes them from what the agent reports. A check alerts after *N* consecutive bad results
(soft → hard state); flapping checks are recognised and kept quiet.

**SNMP** checks read one numeric OID from NAS, switches and UPS (v2c or v3). In the OID catalog, tick entries and
**New template from N selected** creates a check template (one check per OID, table columns per instance); in the
template editor an SNMP check has a catalog picker. **SNMP traps (v2c)**: an optional receiver stores the traps of
inventory nodes (matched by source address, no SNMP credentials needed), shows them with names on the **SNMP traps**
page, and each trap has an **Alert** button that creates a check (`snmp_traps.recent`) which opens a problem when it
arrives and closes it by itself after a window without new traps. **MIB files** (`.mib`, `.txt`) give names to OIDs
(only names are kept; standard names are built in). Turn the receiver on with the `snmp-traps` profile (`COMPOSE_PROFILES` in `deploy/.env`) and
`JANUS_SNMP_TRAP_COMMUNITIES`; devices send to port 162/udp. SNMPv3 traps are not accepted yet.
The node page has telemetry charts from 5 minutes to 90 days (long ranges come from continuous aggregates).

**Problems** lists open problems and history; acknowledge them with a comment, or schedule a
**downtime** for a node, a check or a group. Children of a node that is down are *unreachable*
and do not notify.

**Notifications** (admins): channels for e-mail (SMTP with or without login, STARTTLS or TLS),
Telegram, webhook (JSON, optional HMAC signature), Discord, Slack and ntfy, with a test button;
rules choose the channel by state, environment, node and check kind, optionally after a delay
(escalation). Secrets are stored encrypted and never shown again.

### Containers

Give a node the **Docker** capability. *Via agent*: install (or reinstall) the agent with
**Allow Docker** — it then relays the Docker Engine API through its outbound tunnel; this is a
root-equivalent permission, written in the node's local policy. *Via SSH*: the SSH user must be
allowed to use Docker; Janus-Ops forwards `/var/run/docker.sock` over SSH.

**Containers** shows each host's containers grouped by Compose project, with logs (also live),
stats, start/stop/restart/pause/remove, start/stop/restart of a whole stack, and a shell in the
browser. Environment variables are listed by name only. Every action and shell is audited.

### Environments and who sees which nodes

**Inventory → Environments** (admins) is the list of environments (prod, staging, …): add your own,
change label, colour and order. In **Users & roles**, a role can see **all nodes** or only the nodes
matching one of its rules; a rule combines environment, tag, group, capability and specific nodes
(all filled-in lines must match, rules add up, and several roles add up too). So one team can have
everything, another only the Docker hosts, another only `lab`. The filter applies to the inventory,
checks and problems, terminals and files, containers and Proxmox hosts; nodes outside it answer
*not found*. The audit log and notification settings stay global.

### Proxmox VE

Give each PVE host the **Proxmox** capability (port 8006, TLS check) with a Proxmox credential: user
and password (`root@pam`, no two-factor) or an API token. Hosts of the same cluster appear as one
cluster, and a host that is down does not hide it. **Proxmox VE** shows quorum, nodes, storage and
every VM and container, with start/shutdown/reboot/stop, snapshots, clone, migration, task logs and
a console in the browser (LXC, VM serial port, node shell). **Backups** audits vzdump archives: no
backup, a failed one, too old for the job's schedule, or not covered by any job.

### Two-factor authentication (optional)

Each user can turn on TOTP from **My account** (click your name in the sidebar): scan the QR code
with any authenticator app, confirm a code, save the 10 recovery codes. From then on sign-in asks
for a code after the password.

TOTP works **behind corporate proxies and in air-gapped networks**: codes are computed from a
shared secret and the clock, the QR code is drawn by the server, nothing contacts the internet.
Keep the server clock in sync (NTP); one 30-second step of drift is tolerated. Seeds are encrypted
with `JANUS_SECRET_KEY`: back it up with the database. A user who loses the phone signs in with a
recovery code, or an admin resets their 2FA from Users & roles.

### Configuration export and import

**Settings → Backup & restore** (`config.export`, `config.import`; admin by default). **Export** writes one JSON file
with the sections you tick: environments, credentials, hosts (tags, capabilities, services, parent), groups, your check
templates, checks, the SNMP OID catalog, notification channels and rules, shared snippets, workflows, and AI providers
with models and routes. Ids are written as names, so the file moves between installations. Secrets (credential values,
notification secrets, AI keys) are included only if you ask (needs `credentials.reveal`) and are encrypted in the file with
a passphrase of at least 12 characters (scrypt + AES-256-GCM); the passphrase is not stored, so keep it. **Import**: choose
the file, **Preview** (the whole import runs and is rolled back: nothing is changed, nothing reaches the vault), then apply;
existing items are left alone or overwritten, and one failing item does not stop the others. Not included: users and roles
(they come from the directory), the audit log, metrics, agents, GitOps stacks, Ansible sources, downtimes and discovery.

### Break-glass account

A local admin account for when the directory is down. It never uses LDAP:

```bash
make breakglass   # prompts for the password (min. 16 characters), creates or rotates it
```

Sign in with username `breakglass` (`JANUS_BREAKGLASS_USERNAME`). Rotating the password ends
all its sessions; every use is audited and logged as a warning.

## Development

| Command | What it does |
|---|---|
| `make deps` | Install backend (uv) and frontend (npm) dependencies |
| `make lint` | ruff, mypy (strict), ESLint, TypeScript |
| `make test` | Backend unit tests |
| `make test/integration` | Schema and sign-in tests against throwaway TimescaleDB and lldap containers |
| `make run` / `make run/ui` | Backend on :8000 (needs `JANUS_DATABASE_URL`) / Next.js dev server on :3000 |
| `make docker/build` | Build `lordraw/janus-ops:<version>` |
| `make breakglass` | Create the break-glass admin or rotate its password |
| `make release` | Tag `v<version>`; CI then publishes the multi-arch image to Docker Hub |

`make help` lists every target. CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs
lint, unit and integration tests and the image build on every push; on a `v*` tag it pushes
`linux/amd64` + `linux/arm64` images (needs the `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`
repository secrets).

## Architecture at a glance

Target architecture. The current release ships the reverse proxy, the FastAPI core with the web UI,
PostgreSQL + TimescaleDB and the LDAP sidecar. Workers, Redis, the agent gateway and the agent
arrive with the phases that need them.

```mermaid
flowchart LR
    subgraph Browser
        UI["Next.js UI<br/>NOC · xterm.js · Monaco · React Flow"]
    end

    subgraph Server["Janus-Ops server"]
        RP["Reverse proxy (TLS :443)"]
        API["FastAPI core<br/>Inventory · Auth/RBAC · Vault · Audit"]
        GW["Agent gateway<br/>(WSS tunnel)"]
        WK["Workers<br/>checks · alerts · ansible · workflows · AI"]
        DB[("PostgreSQL 16<br/>+ TimescaleDB")]
        RD[("Redis")]
        LD[("LDAP directory<br/>(sidecar)")]
    end

    subgraph Managed["Managed infrastructure"]
        AG["janus-agent (Go)<br/>telemetry · docker proxy · exec/PTY"]
        SSH["SSH targets"]
        PVE["Proxmox VE API"]
        SNMP["SNMP devices"]
    end

    LLM["Self-hosted LLM<br/>Ollama / vLLM / SGLang"]

    UI <--> RP
    RP --> API
    RP --> GW
    API --> LD
    AG -- "outbound WSS :443<br/>(proxy-aware)" --> RP
    API <--> DB
    API <--> RD
    WK <--> DB
    WK <--> RD
    GW <--> RD
    WK --> SSH
    WK --> PVE
    WK --> SNMP
    WK --> LLM
```

Full functional specification: [docs/specs.md](docs/specs.md) ·
Implementation plan, ADRs and roadmap: [docs/PLAN.md](docs/PLAN.md)

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12+, FastAPI, SQLAlchemy 2.0 (async), Alembic |
| Data | PostgreSQL 16 + TimescaleDB (Community Edition), Redis |
| Identity | LDAP directory as a Docker sidecar (users & groups → roles), optional OIDC single sign-on, TOTP, local break-glass admin |
| Workers | Async task queue + scheduler (see ADR in [docs/PLAN.md](docs/PLAN.md)) |
| Integrations | AsyncSSH, aiodocker / Docker Engine API, Proxmox VE REST API, pysnmp, ansible-runner |
| Frontend | Next.js (App Router, static export served by the API), TypeScript, Tailwind CSS v4; later shadcn/ui, TanStack Query, Zustand, ECharts, Monaco, xterm.js, React Flow |
| Packaging | One image `lordraw/janus-ops` (amd64/arm64), Docker Compose with Caddy for TLS |
| Agent | Go, `CGO_ENABLED=0` static builds for `linux/amd64`, `linux/arm64`, `linux/arm`, and a Windows service (`windows/amd64`) |
| AI | OpenAI-compatible providers (Groq, OpenRouter, NVIDIA, Cloudflare, Mistral, Cerebras, Ollama, vLLM, …) with keys in the vault and fallback routes; MCP tool servers (`linux-mcp`, `proxmox-mcp`) run with `docker run -i` |

## Design system — *Obsidian Graphite NOC*

A dark, high-density NOC theme with Checkmk-grade status contrast.

<img src="res/obsidian-graphite-palette-sheet.png" alt="Obsidian Graphite palette" width="720" />

| Token | Hex | Usage |
|---|---|---|
| `--bg-canvas` | `#090A0F` | Main background |
| `--bg-surface` | `#12141D` | Cards & panels |
| `--bg-elevated` | `#1B1E2B` | Modals, table headers, hover |
| `--border-default` | `#262A3B` | 1px dividers |
| `--accent-primary` | `#10B981` | Live / active / healthy |
| `--accent-telemetry` | `#22D3EE` | Charts, sparklines, CLI |
| `--accent-ai` | `#818CF8` | Janus AI diagnose & RCA |
| `--text-primary` | `#F1F5F9` | Hostnames, KPI values |
| `--text-nav` | `#94A3B8` | Inactive navigation items |
| `--text-muted` | `#64748B` | IPs, timestamps, logs |

Status badges: **OK** `#10B981` · **WARN** `#F59E0B` · **CRIT/DOWN** `#EF4444` · **UNKNOWN** `#8B5CF6` · **OFFLINE** `#475569`.
Typography: **Inter** for UI, **JetBrains Mono** (tabular numerals) for metrics.
Logo, favicons, tokens, base CSS, reference components and the app-shell mockup live in
[`res/`](res/) — see [res/README.md](res/README.md).

## Project status & roadmap

> 🚧 **Pre-1.0 (0.24.x).** Available today: the single `lordraw/janus-ops` image, LDAP
> sign-in, user/role/permission management, optional TOTP, break-glass account, hash-chained
> audit log, inventory and credential vault (phase F0), **web SSH bastion** with host key
> pinning, session recording, SFTP browser, command broadcast and snippets (phase F1),
> **Go agent with SSH bootstrap, telemetry and NOC dashboard** (phase F2), **alerting with checks,
> problems, downtimes and notifications** (phase F3), **Docker containers and Compose stacks via the
> agent or SSH** (phase F4), **Proxmox VE** (F5), **Ansible** (F6), **AI Copilot** (F7). Phase F8 is in
> progress: **commands executed through the agent**, including approved Copilot actions, **GitOps**
> for Compose stacks from Git (API and web UI) and **SNMP v2c/v3 checks** for NAS, switches and
> UPS. Visual workflow editor and resume of interrupted runs after a restart are done. Release 0.10 adds the
> **Windows agent**, **AI providers with fallback routes**, **MCP tools** for the Copilot, the **Operate** chat and the
> **archive with retention**. Release 0.13 adds **SNMP v2c traps and MIB names**, check templates built from the OID catalog,
> **configuration export and import**, showing a credential's secret with its own permission, the Copilot knowing which
> hypervisor a VM runs on, chosen models picked from lists, 5 and 15 minute charts and a round of UI polish. Releases 0.14–0.20 add **RDP in the browser** (guacd), the Proxmox graphical console, **credentials by reference** (OpenBao/Vault KV), GitOps over SSH, **VM and Docker probes**, **capacity forecast**, **alerts as a workflow trigger** and **approvals on Telegram** (off by default) and **single sign-on with OpenID Connect**. Release 0.21 adds **SCP sources for Ansible**, a **terminal configurator** for the Compose stack, **external volume checks** and Network watch up to /21. Release 0.24 adds a
**[Homepage widget](docs/HOMEPAGE.md)** (hosts and open problems by category on a gethomepage.dev dashboard); see the [changelog](CHANGELOG.md).

| Phase | Scope |
|---|---|
| **F0** Foundations | Monorepo, CI, compose stack, LDAP login/RBAC, inventory, vault, audit log, UI shell & design system |
| **F1** SSH Bastion | Web terminal, vault-backed credentials, SFTP, session audit |
| **F2** Agent & Telemetry | `janus-agent` enrollment, WSS tunnel, metrics ingest, NOC dashboard |
| **F3** Alerting | Check states, hysteresis, ack/downtime, dependencies, notifications |
| **F4** Containers | Docker via agent, logs/stats/exec, Compose stacks |
| **F5** Proxmox | Cluster overview, VM/LXC lifecycle, snapshots, backup audit, console |
| **F6** Ansible | Dynamic inventory, playbook catalog, live runs |
| **F7** AI Copilot | RCA on alerts, action plans with human approval |
| **F8** In progress | Commands via agent and approved actions, GitOps with signed webhooks, SNMP v2c/v3 checks (done); visual workflows, resume after restart, GitOps web UI, private Git repositories over https with a vault token (done); Windows agent (service, metrics, PowerShell install), AI providers with fallback routes, MCP tools, Operate chat, archive and retention (done in 0.10) |
| **F8+** | Agent PTY & auto-update (done), external secret manager (done); remote desktop (RDP), credentials by reference, SNMPv3 traps and trap forwarding, **OIDC single sign-on** (done); SNMP v2c traps with MIB names, VM-to-hypervisor link for the Copilot, SNMP templates from the UI, short-range charts (5 and 15 minutes) and the continuous aggregates are done |

Details, acceptance criteria and open decisions: [docs/PLAN.md](docs/PLAN.md).

## Repository layout

```
janus-ops/
├── agent/           janus-agent (Go): telemetry, disk buffer, outbound WebSocket
├── proto/           agent ⇄ server protocol
├── backend/         FastAPI control plane (package janus_ops, Alembic migrations, tests)
├── frontend/        Next.js web UI, exported as static files into the image
├── deploy/          compose.yaml, compose.build.yaml, Caddyfile, .env.example
├── scripts/         gen-env, integration tests, release
├── docs/            specs, PLAN (ADRs, roadmap), Docker Hub overview
├── res/             Brand & design resources (logo, favicons, tokens, mockups)
├── Dockerfile       Single image: UI build, agent binaries, Python venv → non-root runtime
└── Makefile         Entry points (`make help`)
```

## Security principles

- The agent **never listens** on a port; all traffic is outbound, authenticated and encrypted.
- Private keys and secrets **never reach the browser**; they are decrypted server-side only when used.
- Every privileged action (shell, restart, playbook, AI action plan) is **attributed and audited**.
- The AI Copilot runs on the provider you configure (self-hosted or hosted, OpenAI-compatible), is **read-only by default**, never sees vault
  secrets and never executes destructive actions on its own.

## License

Janus-Ops is released under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE).

Janus-Ops runs on TimescaleDB Community Edition, which has its own license, the
[Timescale License (TSL)](https://www.tigerdata.com/legal/licenses). The TSL is free for self-hosted use.
