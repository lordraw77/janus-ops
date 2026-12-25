# Changelog

## 0.24.0 — 2026-12-25

**Added**
- [Homepage](https://gethomepage.dev/) widget: `GET /api/v1/homepage/summary` returns hosts, agents, open problems by
  state and by category, and the five worst ones. Off unless `JANUS_HOMEPAGE_TOKEN` is set; setup in
  [docs/HOMEPAGE.md](docs/HOMEPAGE.md).

## 0.23.2 — 2026-12-24 (migration 0055)

**Added**
- Syslog: the days the messages are kept are set in **Settings → General** (default 30, 1–3650; permission
  `archive.manage`). The receiver applies a change within a minute. `JANUS_SYSLOG_KEEP_DAYS` is the default when nothing
  is set there.

**Changed**
- Logs: the **Host** list holds only the hosts that have sent messages.

## 0.23.1 — 2026-12-23

**Fixed**
- Syslog: the `syslog` container of 0.23.0 started a second web server instead of the receiver. Stop it until you update
  (`docker compose stop syslog`).

## 0.23.0 — 2026-12-23 (migration 0054)

**Added**
- **Remote syslog** (compose profile `syslog`): a receiver on 514 UDP and TCP (RFC 3164 and 5424) for the hosts of the
  inventory, and a **Logs** page to search them by text, host, severity and time, with live refresh. Messages are kept 30
  days, compressed after two; each host is limited to 3000 a minute. No new component: they are stored in TimescaleDB.

**Changed**
- AI: the single endpoint (Settings → AI models & tools and `JANUS_AI_*_BASE_URL`) accepts `http://` too, as the AI
  providers already did. With `http`, data and API key travel unencrypted.

**Fixed**
- AI settings: the browser no longer fills the model and API key fields with the console login.
- An empty `JANUS_AGENT_RELEASE_PUBLIC_KEY` is reported as not configured instead of not valid.

## 0.22.0 — 2026-12-23

**Added**
- SSH bastion: **download a recorded session** as text, JSON (each line with its time) or asciicast, from Recorded
  sessions, the Archive and the replay window. Downloads are written to the audit log (`ssh.recording_downloaded`).
  Also `GET /api/v1/terminal/sessions/{id}/recording?format=txt|json|cast`.
- **Tags**: the host form and Discovery show the existing tags to click, and a field for a new one.

**Changed**
- Containers: updating one container has a labelled **Update** button, and the **update** badge found by a check is a
  button too.

**Fixed**
- Containers: **Update all** with the filter *No stack* also recreated the containers of the stacks.

## 0.21.2 — 2026-12-22

**Changed**
- **Suggested checks** are grouped into System, Disks and Ports, one row per disk or service: add a single check, all the
  checks of a disk or service, a whole group or everything. Metric and thresholds show on hover. Replaces the dotted line
  of 0.21.1.

## 0.21.1 — 2026-12-22

**Changed**
- Suggested checks: a dotted line ties each check to its **+** button.

## 0.21.0 — 2026-12-22 (migration 0053)

**Added**
- **Configuration menu in the terminal**: `scripts/configure.sh` (`make configure`) writes `deploy/.env` (address and TLS,
  version, internal or external directory, OIDC, compose profiles and overlays, secret manager, agents, AI), keeps
  existing secrets, saves a backup and checks the result with `docker compose config`. `make docker/*` now also uses
  the overlays listed in `COMPOSE_FILE`.
- **External volumes** (Linux agent): `mount.up` tells whether each volume of `/etc/fstab` and each network share (NFS,
  CIFS, Ceph, GlusterFS, sshfs…) is mounted and answering, and network shares now report their use. **Discovery** proposes
  a check per volume. A share mounted outside fstab that gets unmounted stops reporting (the check turns UNKNOWN).
  **Update the agents** to get it.
- Network watch: networks up to a **/21** (larger than 1024 addresses are swept in batches).
- **SCP sources for Ansible** (`scp://[user@]host[:port]/dir`), next to SFTP, for servers that have no SFTP subsystem
  (routers, appliances, minimal images). SSH key or password from the vault, host key pinned on the first sync, same size
  and count limits (the download is stopped while it runs if it passes them). The remote side follows its own symbolic
  links: use a directory you trust.
- `scripts/agent-e2e.sh` (`make agent/e2e`): AC-04 test of the agent bootstrap on virtual hosts in Docker (Debian, Rocky,
  amd64 and arm64 under qemu).

**Fixed**
- `deploy/.env.example` still set `JANUS_VERSION=0.17.1`: a new installation from the published image got that version.
- The Docker Hub quick start did not download `caddy-entrypoint.sh`, which `compose.yaml` mounts.

## 0.20.0 — 2026-12-07 (migration 0052)

**Added**
- **Single sign-on with OpenID Connect**, next to LDAP and the break-glass account (off unless `JANUS_OIDC_ISSUER` is
  set). The sign-in page shows a button (`JANUS_OIDC_LABEL`). Authorization code flow with PKCE (S256), state and nonce,
  bound to the browser by a short-lived cookie, so no server-side state; the id_token is verified against the
  provider's JWKS (asymmetric algorithms only, never `none` or HS*), issuer, audience/`azp`, expiry and nonce. Missing
  claims are read from userinfo (same `sub`). Groups from `JANUS_OIDC_GROUPS_CLAIM` map to roles through the roles'
  group names, read at each sign-in. Accounts are tied to (issuer, subject); a provider user whose name belongs to an
  LDAP or break-glass account is refused (`account_conflict`). Janus-Ops TOTP is still asked when the user enabled it.
  Users & roles lists them as **SSO** (disable, reset 2FA; name, e-mail and roles stay with the provider); their
  password cannot be changed here. Sign-ins and failures are audited with `method: oidc`.

## 0.19.0 — 2026-12-04 (migrations 0049, 0050, 0051)

**Added**
- **Approve workflow steps on Telegram.** An Approval step can name a Telegram channel: the request goes there with
  Approve / Reject buttons and the message shows who decided. Only the Telegram user ids in the channel's new
  **Approvers** list can decide; a tap by anyone else is refused and audited. Decisions are audited as
  `telegram:<user>`. The server polls `getUpdates` only while an approval waits, so nothing is exposed to the internet
  (the bot must have no webhook). If sending fails the approval stays pending in the console. **Off by default**: set
  `JANUS_TELEGRAM_APPROVALS=true` to turn it on; until then an approval step is decided in the console only.
- **Alerts start workflows, with the target of the alert.** The alert trigger can be narrowed by check, **node**,
  **probe** (a name or a prefix such as `docker.`) and severity. A Container, the new **Docker stack** or a Proxmox guest
  step can take its target from the alert (`from_alert`): the VM of a `proxmox.vm_*` check, the stack or container of a
  `docker.*` check, on the check's host; the Proxmox node and the kind are looked up when it runs. Messages can quote
  `{{trigger.node}}`, `{{trigger.check}}`, `{{trigger.state}}`, `{{trigger.output}}`, `{{trigger.target}}`. A step that
  acts on the node of the alert, with no node in the trigger, can only be saved by a user whose scope is every node; such
  steps still wait for approval unless marked unattended. Recipes: `start-vm-on-alert`, `restart-stack-on-alert`.
- **Capacity forecast** (new check kind `forecast`): days until a telemetry series reaches a limit, from a straight line
  fitted to the last 2–720 hours. Configurable series, labels, window and limit; alert *below* N days.
- **More probes.** VM: `proxmox.vm_cpu_pct`, `vm_mem_pct`, `vm_uptime_s` (an unexpected reboot). Docker, one container:
  `docker_container.running`, `healthy`, `restarts`, `mem_pct`. Docker, a stack: `docker_image.stack_outdated` (a newer
  image in the registry, asked at most once an hour). Templates **Proxmox VM (one guest)** and **Docker stack**.
- **Monitoring of a Docker stack and of a VM's state**, as new probes for the `probe` check kind (no schema change).
  `docker.stack_not_running`, `docker.stack_unhealthy` and `docker.stack_running` read a Compose project of a node with the
  `docker` capability (argument `stack`); `proxmox.vm_running` is 1 when the VM or container `vmid` is running and 0 when
  not (a `lt 1` critical threshold turns a stopped VM into an alert; a vmid that disappears is critical). The New check form asks for the **VM id** or the **Stack**.
- **RDP in the browser** (Windows, and Linux hosts that run xrdp): a new **Remote desktop** page. A node gets an `rdp`
  capability (port, security mode, certificate check, domain) with an "RDP user + password" credential; the session goes
  through **guacd**, a sidecar of the new `rdp` compose profile (own network, nothing published). The address and the
  password come from the inventory and the vault, never from the browser. Needs the new `rdp.connect` permission
  (operators have it); every session is audited. Ctrl+Alt+Del, full screen, dynamic fit.
- **Proxmox: graphical console (noVNC)** for VMs, next to the serial console. No serial port or getty needed.
- **Credentials by reference**: point a credential at a secret that other people already keep in the OpenBao/Vault KV.
  Janus-Ops stores only the pointer, reads the latest version at each use, and never writes, rotates or deletes it. Only
  paths under `JANUS_BAO_EXTERNAL_PREFIXES` can be referenced (never Janus-Ops's own prefix). `secrets migrate` leaves
  them alone.
- **GitOps over SSH**: repositories as `git@host:org/repo.git` or `ssh://`, with a deploy key from the vault (put on the
  node for the run only, removed after), and a stack can run **over SSH without an agent** (`via`). https repositories keep
  using a user + token or password credential.
- **Containers: stack from a Compose file** runs the node's own `docker compose` (through the agent or SSH) and falls back
  to the helper container when the node has no compose CLI.

**Changed**
- The docs no longer list the Windows agent as missing: it has been built since 0.10 (service, metrics, shell, signed update).

## 0.17.1 — 2026-11-30

**Added**
- Inventory: **Import** loads many nodes from a CSV file (comma, semicolon or tab; name, address, environment, description,
  tags, groups, parent, SSH credential/port/user). A preview shows what each row would do, a bad row is reported and the rest
  goes on, parents may come after their children, and existing nodes are skipped or updated in the filled columns.
  `POST /api/v1/nodes/import` (`inventory.manage`).

## 0.17.0 — 2026-11-30

**Added**
- Network watch: the **vendor** of each MAC (IEEE registry, shipped with the app; a random/private MAC says so), and an
  optional **channel told about each new device** (Network watch → History). The first sweep of a network is not reported.
- GitOps: removing a stack can also **take it down on the node** (`docker compose down`, volumes kept, checkout deleted). If that
  fails the stack is kept.
- Shell through the agent: an optional **as user** field runs the shell as a local account instead of the agent's (needs an
  agent running as root; **reinstall/update the agent** to get it: older agents are refused, not silently run as root).
- SNMP traps: **SNMPv3** senders are accepted (`JANUS_SNMP_TRAP_V3_USERS`, with each sender's engine id), and traps keep the
  version they arrived with. The receiver now needs communities, v3 users, or both.
- SNMP traps: stored traps can be **relayed to other managers** (`JANUS_SNMP_TRAP_FORWARD`), with the original source in
  `snmpTrapAddress.0`. IP address values in traps now show as dotted text instead of hex.
- SNMP: **v1** devices can be polled (capability version `v1`, community credential).

## 0.16.1 — 2026-11-27

**Added**
- Cloud-init profiles: a **Guest agent** block that installs and starts `qemu-guest-agent`. Rocky, CentOS and most cloud
  images do not ship it, but the VM is created with the agent on, so Proxmox could not read the IP or shut the VM down cleanly.

**Fixed**
- Profiles on RHEL, Rocky and CentOS: the **proxy for dnf** is now written as a file (`/etc/dnf/dnf.conf`) instead of a
  command. Proxmox turns on a package upgrade at first boot and cloud-init runs commands after it, so on a network that needs
  the proxy the upgrade failed before the proxy was set. Debian and Ubuntu were not affected.
- The **DNS servers** of a profile are also given to Proxmox as the VM's `nameserver`, which cloud-init applies with the
  network, before the first package upgrade (the block's own commands run later). Unless the deploy form has its own DNS.
- A profile saved before a block existed shows it switched off instead of failing.

## 0.16.0 — 2026-11-27

**Added**
- **Deploy VM** tab on the Proxmox page: creates a VM from a **cloud image** (qcow2/img) with **cloud-init**. You choose the
  node (the least loaded one that has room for the VM is suggested, and can be changed), the VM name and ID (the next free ID
  is filled in and checked), the memory (write `1GB`, `16GB` or `512MB`: it is converted to MB), the disk size, the
  datastore, the bridge and the image, and the network: DHCP or a static IP with gateway and DNS, plus user, password and SSH
  keys. The datastores are read from the cluster, **Ceph RBD** first. The disk is grown to the size asked and the VM can be
  started right away; the password never reaches the audit log. Needs `proxmox.manage`.
- **Cloud-init profiles** (Proxmox → **Cloud-init** tab). A profile is a set of settings, each with its own switch, that a new
  VM can receive: **sudo without password** for the user of the deploy form, SSH with password, keyboard layout, DNS servers,
  proxy (environment, shell, systemd, apt or dnf), CA certificates, and a custom part (commands, files, other cloud-config
  keys). In the **Deploy VM** tab you pick a profile and switch each block on or off for that VM, see the YAML it will
  receive, and choose the OS family (Debian/Ubuntu or RHEL/Rocky/CentOS: DNS, keyboard, proxy and SSH are set up differently).
  **Upload YAML** reads a cloud-config file you already use and builds the profile from it; what is not recognised is kept in
  the Custom block, and a `users` section (with its password) is dropped. The settings go to the VM as cloud-init
  vendor-data: the file is written in the Snippets folder of a storage over SFTP, so the Proxmox node needs the SSH
  capability. Needs `proxmox.manage` to change profiles.
- `JANUS_PVE_IMAGES_PATH`: where the cloud images are kept on the Proxmox storages (the base directory of a storage or the
  folder itself). Unset = the images of every storage of the node. Proxmox lists `.qcow2`, `.raw` and `.vmdk` only in a storage with
  the content type **Import** (folder `import/`) and `.img` and `.iso` only in **ISO images**; a file in ISO is used by its path,
  which Proxmox accepts for `root@pam` (user and password) only, an Import volume works with an API token too. The disk
  storages and the network file systems that Proxmox mounts itself (`/mnt/pve/<id>`) are handled. Migration `0047`.

## 0.15.0 — 2026-11-27

**Added**
- **Network watch** (like WatchYourLAN). A new **Network watch** page sweeps the networks you choose with ARP and ping every
  1 minute to 1 day (set per network, in the background or with **Sweep now**) and lists every address that is up with its
  MAC and DNS name. Each address and MAC pair is kept with its **history**: when it came online, went offline, an address
  that answers from a **different MAC**, a MAC that appears on a **different address**. A host shows an availability strip
  (24 hours to 90 days), its percentage of time up and its events; a **Changes** tab is the feed of all of them, and a chart
  shows the hosts up over time. History is deleted after a configurable number of days (90 by default). Needs
  `inventory.manage`.
- In Network watch, an address that is a node of the **inventory** is marked with a badge linking to it, and the host list can
  be filtered to the hosts in or out of the inventory. **Scan a network now** scans a network typed by hand and saves the
  result (hosts and history); it can be kept as a watched network or saved as paused.
- **Compose profiles.** The optional pieces are now profiles of the one `deploy/compose.yaml`, turned on with
  `COMPOSE_PROFILES` in `deploy/.env`: **`snmp-traps`** (the receiver in its own container, publishing UDP 162; replaces
  `compose.snmp-traps.yaml`), **`lan-watch`** (the LAN scanner on the host network, with a loopback relay to the database)
  and **`openbao`** (replaces `compose.openbao.yaml`: set `JANUS_BAO_CA_FILE=/etc/janus-ops/openbao-tls/ca.crt`).
  `compose.build.yaml`, `compose.release.yaml`, `compose.mcp.yaml` and `compose.external-directory.yaml` stay separate
  because they change the app's own settings. New commands `janus-ops lan-scan` and `janus-ops snmp-trap`; the workers
  report through a heartbeat, so the pages say when one is not running. "Sweep now" is a request the scanner picks up.
- Network watch scans with no capability: the scanner pings through the kernel's unprivileged ICMP socket and reads
  `/proc/net/arp`. Networks up to a /22. Migrations `0044` to `0046`.

**Fixed**
- The migrations test now lists the SNMP trap and MIB tables of 0043.

## 0.14.0 — 2026-11-26

**Added**
- **Dashboard cards, three orders and a compact view.** A selector in the health panel orders the host cards by **name**
  (A-Z or Z-A), by **load** (the busiest first or last, on CPU, RAM, disk or load, hosts without a reading always
  last) or **free**, by dragging a card by its handle. **Compact** shrinks a card to two lines: name, address,
  environment and buttons, then state, uptime and the numbers for CPU, disk and load. The choice is saved per
  browser. The **Unhandled problems** panel no longer grows with the number of problems: it stops at the height of the
  health panel and scrolls, with its header kept in view.
- **Workflow management steps.** Eight new steps next to Command, Notification and Approval: **Service** (systemd unit or
  Windows service: status, start, stop, restart, reload), **Container** (Docker: status, start, stop, restart),
  **Process** (check by exact name, or kill with TERM, HUP, INT or KILL), **Proxmox guest** (status, start, shut down,
  stop, reboot, snapshot, waiting for the task), **HTTP check** and **Port check** (against the node's own address, so
  no free URL), **Check state** (read a check, optionally waiting until it reaches a state) and **Wait**. Each step builds
  its operation from validated fields (no shell), and a status step can succeed when the target is running or stopped
  so a condition can react to it.
- **Retries, unattended steps and quoting.** Any step can be tried again up to 5 times, 1 to 300 s apart (not for a wrong
  setup). A step that changes something still waits for a person by default; the author can tick **Run without waiting
  for approval** on that step for automatic fixes, and the audit log records `workflow.step.unattended` and
  `workflow.step.executed` for each run. A notification can quote an earlier step with `{{step.output}}` or
  `{{step.status}}`. A run interrupted by a restart while one of these steps was in flight is marked failed, as for commands.
- **Workflow recipes** in `examples/workflows/` (restart a service on an alert, container watchdog, snapshot then
  upgrade, stop a runaway process), checked by a test.
- **Guide.** A **Guide** entry in the menu (Help) opens a detailed, searchable manual of every feature, chapter by chapter
  and in the order of the menu, with 52 screenshots taken on a demonstration installation (sample hosts, real agents,
  traps and an AI diagnosis; nothing from a real infrastructure). It is open to every signed-in user and also reachable from
  Ctrl+K. The text is `frontend/lib/guide.ts`, the images are in `res/guide/` (copied to `public/guide/` at build); a test
  checks that every screenshot exists and none is unused.
- **Wiki and site.** The GitHub wiki is generated from the Guide (`scripts/gen-wiki.mjs`, published by `scripts/publish-wiki.sh`),
  and the GitHub Pages site gains a screenshots gallery, a documentation section and an access-control card.

**Fixed**
- The contents of the **Guide** now stay in place while the chapters scroll (the page container no longer
  clips the sticky panel).

## 0.13.0 — 2026-11-26

**Added**
- **Short-range telemetry charts.** The node page has 5 and 15 minute ranges (10 s buckets, one point per agent sample,
  seconds on the time axis) that refresh every 10 s instead of 30.
- **The Copilot knows where a VM runs.** When the node of a problem is a Proxmox VM or container (matched by node name
  or agent hostname against the guest name, first label only), the diagnosis also gets a `hypervisor` block: cluster,
  guest status, lock and HA state, guest load, and the host's status, CPU, memory and number of running guests. Read-only,
  cached 30 s, and silent when nothing matches or the API is unreachable. Several guests with the same name are listed
  as candidates.
- **SNMP templates from the UI.** In the OID catalog, tick entries and "New template from N selected" creates a check
  template (one SNMP check per OID, table columns as per-instance checks). In the template editor an SNMP check has a
  catalog picker that fills the OID, the table flag and the name, so the parameters JSON is only needed for scale and
  timeout.
- **SNMP traps (v2c) and MIB files.** An optional receiver (`JANUS_SNMP_TRAP_PORT`,
  `JANUS_SNMP_TRAP_COMMUNITIES`; ready-made `deploy/compose.snmp-traps.yaml` publishes it as 162/udp) stores the traps
  of inventory nodes, matched by source address (no SNMP capability or credential needed). Anything else is dropped and counted,
  each source is limited to 120 traps a minute, traps are kept 30 days. New **SNMP traps** page: the traps with
  names, their values, the receiver status, and **MIB files** (upload `.mib`/`.txt`: only names and OIDs are kept, no
  compiler and nothing executed; standard names such as linkDown and ifOperStatus are built in). New probe
  `snmp_traps.recent` (checks of kind probe, any inventory node): the number of traps in the last N
  minutes, optionally only under an OID, graded with the usual thresholds, so a trap becomes a problem that closes by
  itself. Each trap in the list has an **Alert** button that creates that check already filled in (this trap type or
  any trap, how long the problem lasts, warning or critical). The Copilot gets the node's traps of the last 24 hours
  with a diagnosis. SNMPv3 traps are not accepted yet (migration `0043`).
- **Export and import of the configuration** (Settings → Backup & restore; permissions `config.export` and
  `config.import`, admin by default). One JSON file with the sections you tick: environments, credentials, hosts (tags,
  capabilities, services, parent), groups, your check templates, checks, the SNMP OID catalog, notification channels and
  rules, shared snippets, workflows, AI providers with models and routes. Ids are written as names (`@node:web01`), so
  the file moves between installations. **Secrets** (credential values, notification secrets, AI keys) are included
  only on request (needs `credentials.reveal`) and travel in one block encrypted with a passphrase of at least 12
  characters (scrypt + AES-256-GCM); the passphrase is never stored. Import: choose the file, **Preview** (the whole
  import runs and is rolled back, nothing reaches the vault), then apply; existing items are left alone or overwritten,
  each item is imported on its own so one failure does not stop the rest. Credentials in the file also need
  `credentials.manage`. Not included: users and roles, the audit log, metrics, agents, GitOps stacks, Ansible sources,
  downtimes, discovery. Checked on the real data: export, wipe in a transaction, import, export again gave identical
  sections for all eleven, and the rollback left the database as it was.
- **Show a credential's secret, with its own permission.** New permission `credentials.reveal` (the admin role has it by
  default; give it to other roles in Users & roles). On Credentials a **Show** button opens the secret in clear
  (password, token, key with its passphrase) for 30 seconds, with a Copy button. Every view is written to the audit
  log (`credentials.revealed`, who and which credential, never the value) before the secret is returned, and the answer
  is never cached. Without the permission there is no button and the endpoint answers 403.

**Changed**
- **AI providers: add and choose in one click.** "Add provider" is now a gallery of the supported providers, each with its
  address already filled in (a second provider of the same kind gets the next free name, for two accounts). Every
  provider has a **Use this** button next to a list of its tested models: that model becomes the first choice of the
  default route and what answered before stays behind it as fallback; the provider in use is marked "in use" and the
  others "fallback".
- **Settings → AI models & tools: pick the main and the second-opinion model from a list.** Two combos offer the tested
  models of your enabled providers; "Use as main model" / "Use as second-opinion model" make the choice the first entry of
  the `default` / `review` route and keep the previous entries as fallback. The old URL/model/key form is now "Single
  endpoint (without providers)", used only while the routes have no model.
- **Spinners where something loads.** Changing the range of a telemetry chart dims the old charts and shows a spinner
  with the range being loaded (a 30 or 90 day chart can take seconds); every "Loading…" placeholder has a spinner;
  the Refresh button of the Docker lists spins while it reloads; Containers → All hosts shows a spinner until the hosts
  have answered.
- **UI polish.** Muted text raised to AA contrast, one visible keyboard focus ring everywhere, fixed full-height
  sidebar with an accent on the active page, modals that take focus (Escape works), lock the page scroll and restore
  focus, red/amber borders on down/unreachable node cards, loading skeleton and "all clear" state on the dashboard.

## 0.12.2 — 2026-11-25

**Added**
- **Describe it, the model drafts it** (needs `ai.use`). *Stacks*: "New stack" and the Compose tab have a box where you
  say what you want; the model writes the Compose file, or changes the one in the editor, and you review it (with a diff
  and Undo) before saving. Literal passwords and tokens are replaced by placeholders before the file leaves the server
  and put back in the answer; the model also sees the host ports already in use. *Checks*: "New check" has a
  "Describe what to watch" box; the model drafts checks from the node's inventory, running units, ports and metric names,
  each draft is validated like a hand-made check, and you load one into the form or create them all. The model is chosen
  among the configured routes and models. Both are audited (model, hash of the request); nothing is saved or run for you.
- **Check kinds `process` and `logs`**. `process`: at least N processes with a name (or text in the command line) run on the
  node, from `pgrep`. `logs`: the journal of a systemd unit (last minutes) or the tail of a file under `/var/log` has no
  line with the error words (default error, fatal, exception, panic); the last matching line is shown. Both run a fixed
  read-only command through the agent (needs "Allow exec", Linux).
- **Backup check: guests not backed up on purpose.** The check has a list of VM/CT ids it leaves out
  (`ignore_vmids`). On an open backup problem the new "ignore guests" button lists what Proxmox complains about so you
  tick the ones you do not back up; the check runs again at once and the problem closes by itself. Audited.

## 0.12.1 — 2026-11-25

**Added**
- **Stacks: view and edit the Compose file, and create new stacks.** The stack dialog has a Compose tab that reads the
  file from the host, validates your change (`docker compose config`), saves it (the old one is kept as `.bak`) and,
  on request, applies it (`docker compose up -d`). "New stack" pastes a Compose file, saves it under
  `/var/lib/janus-ops/stacks/<name>` on the host and starts it. Works on agent and SSH hosts alike: a throwaway
  `docker:28-cli` container (pulled on first use) mounts the stack directory; nothing is installed on the host.

**Fixed**
- Volumes and Disk looked empty while loading: `/system/df` takes seconds on a host with many volumes. Volumes now
  load at once (sizes on request with "Show sizes"), and every section shows a loading message.

## 0.12.0 — 2026-11-24

**Added**
- **Docker area: Stacks, Images, Volumes, Networks and Disk** next to Containers, for each Docker host. Stacks are the
  Compose projects found from container labels: services, containers, networks, volumes and images, with start,
  restart, stop, pull + recreate and the new `down` (containers and networks; "down + volumes" also deletes the data).
  Images: pull, remove, prune dangling or unused. Volumes: size, stack and use, remove, prune unused. Networks: subnet,
  gateway, attached containers, remove, prune. Disk: space used and reclaimable, remove stopped containers, clear
  build cache. Changes need `containers.manage` and are audited. The Compose file itself is not read or edited.

## 0.11.2 — 2026-11-24

**Added**
- **Problems history shows how each one ended**: "Recovered" when the check came back OK by itself, or
  "Closed by <user>: <comment>" when someone closed it from the console (single or bulk). Migration 0042 adds
  `problem.closed_by` and `close_comment`; problems closed by hand before this release show as recovered.

## 0.11.1 — 2026-11-24

**Added**
- **Close a problem by hand** (Problems → Open, the new button on each row; `POST /problems/{id}/close`, needs
  `monitoring.manage`). The problem moves to the history and the check runs again at once: if it still fails, a new
  problem opens and notifies again, so to silence a real problem use Acknowledge or a downtime. An optional comment
  is kept in the audit log (`monitoring.problem_closed`).
- **Select several problems** (Problems → Open): a checkbox per row and "select all" on what the filters show, then
  **Acknowledge** or **Close** them in one step (`POST /problems/bulk`, up to 200). Each problem is audited as if it were
  done alone (with `bulk: true`); problems already closed or outside your scope are skipped and counted.

## 0.11.0 — 2026-11-24

**Added**
- **Windows agent: interactive shell** in the web terminal (Terminal → the node, through the agent, no SSH credential). It
  opens PowerShell on a pseudo console (ConPTY, Windows 10 1809 or later) as SYSTEM, only if the node's local policy
  allows it: the install dialog has a new "Allow shell" option, off by default (a reinstall changes it).
- **Windows agent: listening ports and service discovery**. The agent reads the listening TCP and UDP sockets with
  their owning process, the running Windows services (the counterpart of the running systemd units) and finds the
  catalog products by process name (PostgreSQL, Apache, nginx, HAProxy, MySQL, MariaDB, Redis, Valkey, MongoDB,
  Memcached, Grafana, Prometheus, Docker, sshd, Mosquitto, InfluxDB) with their port. Template suggestions and
  macros that follow a port, a process or a unit now work on Windows nodes. Configuration files are not read on
  Windows. Needs the new agent.

**Fixed**
- The Windows install command did not give the agent the release public key, so a Windows agent installed that way
  refused signed updates (`update_not_configured`). It does now. Agents installed before this fix must be
  reinstalled once.

## 0.10.2 — 2026-11-24

**Added**
- **Signed update for the Windows agent**: "Update agent" and "Update all" now work on Windows nodes. The Windows binary has
  its own signature (`janus-agent-windows-amd64.exe.sig`, platform `windows-amd64`), so a signature made for the Linux
  binary of the same architecture is never accepted. The running file is renamed to `.old`, the service recovery
  restarts it, and a rollback puts the old binary back if the new one does not connect. `make agent/sign`,
  `make release` and the image build now sign and check the `.exe` as well. A Windows agent older than this release
  must be reinstalled once (it cannot update itself).

## 0.10.1 — 2026-11-22

**Added**
- **Deeper service discovery on the agent**: besides PostgreSQL and Apache, the Linux agent now finds nginx, HAProxy,
  MySQL, MariaDB, Redis, Valkey, MongoDB, Memcached, Elasticsearch, RabbitMQ, Grafana, Prometheus, Docker, sshd,
  Postfix, dnsmasq, Mosquitto, InfluxDB and Nginx Proxy Manager (its ports and the domains of its proxy hosts), and reads their configuration files (ports, bind address, data directory,
  config file path, a few security settings such as `PermitRootLogin`). It is read only, from a fixed list of keys:
  no password, token or key is ever read, and a value that looks like a URL with credentials is dropped. The node
  page shows them under "Services found"; the nginx template takes its HTTP/HTTPS ports from the configuration.
  Needs the new agent version: nodes keep working with the old one.
- **Host discovery** (Inventory → Discovery): scan an IPv4 network (up to 4096 addresses) for hosts answering on TCP
  port 22, or any port you choose. Each host shows its reverse DNS name and SSH banner. Scan once on demand, or save
  the network and scan it every 15 minutes to a week: new hosts wait in a list until you add them to the inventory
  (pick an existing SSH credential or create one on the spot) or ignore them. Needs `inventory.manage`; every scan
  and import is audited. Migration `0041`.
- **Templates for the well-known server software**: about 140 built-in templates (databases, web servers and proxies,
  message brokers, container runtimes including Docker, monitoring, mail, DNS/LDAP/VPN/file services, CI and
  repositories), one per product, from one table (`monitoring/service_catalog.py`). Each has a service check, a port
  check per listening port, an HTTP health check where the product has one, discovery rules (unit, process, port)
  and macros the agent fills in. Six new template categories (migration `0039`). Reading a product's own numbers
  (queries, status pages) still needs a connector: only PostgreSQL, Apache and Proxmox have one.
- **Every one of those products is also a node service** (Inventory → Services, grouped by category): its port and,
  where it has one, its health URL, with no credential. New probes read them from the server, without the agent:
  `service_tcp.latency_ms`, `service_http.latency_ms`, `service_http.status`; the templates use them. Migration `0040`
  (the kind of a service is checked by code, not by a fixed list).

## 0.10.0 — 2026-11-21

**Added**
- **Windows agent**: a Windows service (`JanusAgent`) with metrics and one-time enrollment, installed with a PowerShell
  one-liner from the node page.
- **AI providers and fallback routes**: providers with presets (Groq, OpenRouter, NVIDIA, Cloudflare, Mistral, Cerebras,
  Hugging Face, Gemini, Ollama, local, custom), several vault-sealed keys per provider, tested models, routes that fall over to
  the next model on a limit, outage, timeout, bad key or missing model, health and usage. `janus-ops ai-import-providers`.
- **MCP tools for the Copilot**: `linux-mcp` and `proxmox-mcp` run with `docker run -i` (optional `deploy/compose.mcp.yaml`),
  configured from the inventory. Operational tools need the new permission `ai.operate`.
- **Operate**: a chat to carry out an instruction on the servers you pick, with a trace of every tool call.
- **Archive and retention**: recorded SSH sessions and Operate chats are archived after X days and deleted after Y
  (defaults 1 and 30); searchable archive page, *keep* flag, bulk delete. Permissions `archive.read`, `archive.manage`.
- **Console**: Settings in tabs, a menu grouped by area and collapsible, sortable tables with host and group filters
  (inventory, credentials, problems, audit log, users, notifications, SSH sessions, containers, Proxmox, Ansible, templates).
- Workflow runs resume after a restart; GitOps supports private https repositories.

**Changed**
- The Copilot's second opinion and the code generator also go through the routes.
- Migrations `0032`–`0038`.

**Fixed**
- Downgrade of migration 0025 no longer fails when TimescaleDB's policy job races the drop of an aggregate.

## 0.9.0 and earlier

See the status notes in [docs/PLAN.md](docs/PLAN.md).
