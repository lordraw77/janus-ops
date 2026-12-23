import { useCallback, useEffect, useState } from "react";

/** Minimal JSON client for the Janus-Ops API (same origin, session cookie). */

export type ApiResult<T> =
  | { ok: true; status: number; data: T }
  | { ok: false; status: number; code: string; retryAfter?: number };

export async function api<T = unknown>(
  path: string,
  options: { method?: string; body?: unknown } = {},
): Promise<ApiResult<T>> {
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, {
      method: options.method ?? "GET",
      headers: options.body === undefined ? undefined : { "Content-Type": "application/json" },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      cache: "no-store",
    });
  } catch {
    return { ok: false, status: 0, code: "network_error" };
  }
  const text = await res.text();
  const json: unknown = text ? JSON.parse(text) : null;
  if (res.ok) return { ok: true, status: res.status, data: json as T };

  let code = `http_${res.status}`;
  const detail = (json as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") code = detail;
  else if (res.status === 422) code = "invalid_input";
  const retry = Number(res.headers.get("Retry-After"));
  return { ok: false, status: res.status, code, retryAfter: retry > 0 ? retry : undefined };
}

const MESSAGES: Record<string, string> = {
  network_error: "The Janus-Ops API is not reachable.",
  built_in: "A built-in template is read only: duplicate it to change it.",
  name_taken: "This name is already used.",
  no_snmp_capability: "The node has no SNMP access configured.",
  no_postgres_service: "The node has no PostgreSQL service: add it in Inventory → the node → Services.",
  no_fritzbox_service: "The node has no FRITZ!Box service: add it in Inventory → the node → Services.",
  invalid_input: "Some fields are not valid.",
  invalid_credentials: "Invalid username or password.",
  no_role: "Your account is not a member of any Janus-Ops role group. Ask an administrator.",
  directory_unavailable:
    "The user directory is unavailable. Try again later or use the break-glass account.",
  account_disabled: "This account is disabled.",
  account_conflict: "This username is already linked to another account.",
  oidc_denied: "Single sign-on was cancelled or refused by the identity provider.",
  oidc_flow_expired: "The single sign-on attempt expired or was started in another browser. Try again.",
  oidc_state_mismatch: "The single sign-on response does not belong to this browser. Try again.",
  oidc_unreachable: "The identity provider cannot be reached.",
  oidc_bad_provider: "The identity provider's configuration is not acceptable. Ask an administrator.",
  oidc_token_failed: "The identity provider did not issue a token. Try again.",
  oidc_invalid_token: "The identity provider's token could not be verified.",
  oidc_no_username: "The identity provider did not send a username.",
  oidc_bad_username: "The username sent by the identity provider is not valid here.",
  password_managed_externally: "Your password is managed by your identity provider.",
  managed_by_provider: "Name, e-mail and roles of this user come from the identity provider.",
  invalid_code: "The code is not valid. Check the time on your phone and try again.",
  mfa_locked: "Too many wrong codes. Sign in again.",
  not_authenticated: "Your session has expired. Sign in again.",
  forbidden: "You do not have permission for this action.",
  admin_only: "Only administrators can grant the admin role or change administrators.",
  already_exists: "A user with this name or e-mail already exists.",
  reserved_name: "This name is reserved for a service account.",
  cannot_delete_self: "You cannot delete your own account.",
  cannot_disable_self: "You cannot disable your own account.",
  cannot_remove_own_admin: "You cannot remove the admin role from yourself.",
  ai_review_not_configured: "The second opinion is off: set JANUS_AI_REVIEW_MODEL (and, if it lives elsewhere, JANUS_AI_REVIEW_BASE_URL).",
  invalid_ai_url: "The endpoint URL must start with http:// or https://.",
  already_running: "This is already running.",
  node_removed: "The node no longer exists.",
  directory_read_only: "Users are managed in an external directory and cannot be changed here.",
  admin_role_fixed: "The admin role always has every permission.",
  builtin_role: "Built-in roles cannot be deleted.",
  role_or_group_exists: "A role with this name or LDAP group already exists.",
  group_in_use: "This LDAP group is already mapped to another role.",
  totp_unavailable: "Two-factor authentication is not configured on this server (JANUS_SECRET_KEY).",
  totp_already_enabled: "Two-factor authentication is already enabled.",
  totp_not_started: "Start the setup again.",
  totp_secret_unreadable: "The stored TOTP secret cannot be read. Ask an administrator to reset it.",
  not_found: "Not found.",
  source_busy: "A run of this source is still in progress.",
  read_only_source: "This source is read-only: only editor and upload sources accept changes.",
  version_conflict: "The file changed since you opened it. Reload and apply your change again.",
  not_a_playbook: "Only .yml and .yaml files can be run as playbooks.",
  invalid_git_url: "The Git URL must be https://, ssh:// or user@host:path, without credentials.",
  credentials_in_url: "Do not put credentials in the Git URL: use a deploy key from the vault.",
  deploy_key_required: "Choose an SSH key credential as the deploy key.",
  credential_not_applicable: "Only Git sources take a deploy key.",
  invalid_ref: "The branch or tag name is not valid.",
  url_required: "A Git URL is required.",
  mount_path_required: "A directory path is required.",
  mount_not_allowed: "This directory is not under an allowed mount root on the server.",
  mount_not_found: "The directory does not exist on the Janus-Ops host.",
  not_syncable: "Only Git and network sources can be synced.",
  git_failed: "The Git repository could not be cloned (check the URL, the branch and the deploy key).",
  git_timeout: "The Git clone took too long.",
  binary_file: "Binary files are not stored in the catalog: only text playbooks and roles.",
  file_too_large: "The file is too large for the catalog (512 KB per file).",
  upload_too_large: "The upload is too large (16 MB).",
  archive_too_large: "The archive is too large once extracted.",
  tree_too_large: "The directory is too large to import.",
  too_many_files: "Too many files (2000 at most).",
  unsupported_archive: "Upload a .yml/.yaml file, or a .zip or .tar.gz archive.",
  bad_archive: "The archive could not be read.",
  symlink_in_archive: "Archives with symbolic links are refused.",
  special_file_in_archive: "Archives with devices or special files are refused.",
  duplicate_path: "The archive contains the same path twice.",
  passphrase_key_not_supported: "Keys protected by a passphrase cannot be used by Ansible runs yet.",
  no_runnable_nodes: "No selected node can run this playbook (see the reasons below).",
  ssh_disabled: "The SSH capability of the node is disabled.",
  no_username: "The node has no SSH user.",
  unsupported_credential_kind: "Only SSH key and SSH password credentials can run playbooks.",
  survey_invalid: "The survey file next to this playbook is not valid.",
  survey_value_invalid: "One of the survey answers does not match its question.",
  survey_required: "A required survey question has no answer.",
  survey_unknown_question: "The run sent an answer for a question the survey does not have.",
  invalid_sftp_url: "Use sftp://[user@]host[:port]/absolute/directory.",
  invalid_scp_url: "Use scp://[user@]host[:port]/absolute/directory.",
  credential_required: "Choose an SSH key or password credential.",
  credential_kind_unsupported: "Only SSH key and SSH password credentials can be used here.",
  sftp_unreachable: "The SFTP or SCP server cannot be reached.",
  sftp_path_not_found: "The directory does not exist on the server.",
  jump_host_not_found: "The jump host is no longer in the inventory.",
  jump_host_ssh_disabled: "The SSH capability of the jump host is disabled.",
  jump_host_needs_key: "The jump host must use an SSH key credential.",
  jump_host_chained: "Chained jump hosts are not supported for playbooks.",
  jump_host_no_username: "The jump host has no SSH user.",
  jump_host_not_pinned: "The jump host key is not pinned yet: connect to it once from the SSH terminal.",
  jump_host_passphrase_not_supported: "The jump host key is protected by a passphrase.",
  host_key_not_pinned: "The host key is not pinned yet: connect once from the SSH terminal first.",
  ansible_not_installed: "ansible-playbook is not installed on the Janus-Ops host.",
  timeout: "The run took longer than the limit and was stopped.",
  run_error: "The run failed unexpectedly: see the server log.",
  name_exists: "This name is already used.",
  empty_file: "The file is empty.",
  no_rows: "The file has a header but no rows.",
  duplicate_column: "A column appears twice in the header.",
  too_many_rows: "The file has more than 5000 rows: split it.",
  import_too_large: "The file is larger than 2 MB: split it.",
  invalid_cidr: "Not a valid network: use CIDR notation such as 192.168.1.0/24.",
  cidr_not_ipv4: "Only IPv4 networks can be scanned.",
  cidr_too_large: "The network is too large: at most 4096 addresses to scan (a /20), 1024 to watch (a /22).",
  subnet_exists: "This network is already saved.",
  not_on_link:
    "This server is not attached to that network, so it cannot see MAC addresses there (ARP does not cross a router). The scanner must run on the host network (compose profile lan-watch).",
  no_mac_seen: "Hosts answer but no MAC address could be read: a router sits between this server and the network.",
  scan_failed: "The sweep failed. See the server log.",
  address_exists: "A node with this address already exists.",
  name_required: "A name is required.",
  name_and_address_required: "Name and address are required.",
  address_required: "An address is required.",
  environment_required: "An environment is required.",
  parent_cycle: "This parent would create a loop (a node cannot depend on itself).",
  unknown_parent: "The parent node does not exist.",
  unknown_credential: "The selected credential does not exist.",
  docker_via_ssh_needs_ssh: "Docker over SSH needs the SSH capability on the same node.",
  jump_host_without_ssh: "The jump host must have the SSH capability enabled.",
  credential_in_use: "This credential is used by some nodes: detach it first.",
  vault_unavailable: "The vault is not configured on this server (JANUS_SECRET_KEY).",
  name_and_body_required: "A name and a command are required.",
  invalid_path: "The path is not valid (it must be absolute).",
  invalid_rel_path: "The path must be relative to the source, without \"..\" or hidden .git folders.",
  no_such_path: "No such file or directory on the server.",
  remote_permission_denied: "The remote account is not allowed to do this.",
  exists: "A file or directory with this name already exists.",
  directory_not_empty: "The directory is not empty.",
  not_a_file: "Only regular files can be downloaded.",
  too_large: "The file is larger than the upload limit of this server.",
  sftp_error: "The SFTP server refused the operation.",
  sftp_unavailable: "The server does not offer SFTP.",
  connection_lost: "The SSH connection was lost. Try again.",
  auth_failed: "The server refused the credential.",
  unreachable: "The server is not reachable.",
  host_key_mismatch: "The server's host key changed: reset the pin in Host keys if expected.",
  no_ssh_capability: "This node has no SSH capability.",
  // agents
  no_agent_capability: "Enable the Janus agent capability on this node first.",
  agent_binary_missing: "The agent binary for this system is not available on the server.",
  update_unsupported_os: "The signed update is only available for Linux agents. Reinstall the Windows agent instead.",
  agent_server_url_not_https: "Agents need an https:// server URL (JANUS_AGENT_SERVER_URL).",
  release_key_missing: "No release public key is configured on the server (JANUS_AGENT_RELEASE_PUBLIC_KEY).",
  release_key_invalid: "The release public key configured on the server is not valid.",
  signature_missing: "The agent binary has no signature file. Sign it with 'janus-ops agent-sign'.",
  signature_invalid: "The signature of the agent binary does not verify against the release key.",
  update_not_configured: "This agent has no release key: reinstall it once (Reinstall / upgrade) to enable signed updates.",
  bad_signature: "The agent refused the update: the signature does not verify against its release key.",
  not_newer: "The signed binary is not newer than the version the agent is running.",
  update_checksum: "The binary was corrupted in transit; the agent kept its current version.",
  update_timeout: "The agent did not confirm the update in time.",
  update_failed: "The update did not complete; the agent kept its current version. On a slow link (Wi-Fi) reinstall it from the node page instead.",
  update_stalled: "The agent stopped confirming the data it received (a very slow or stuck link); it kept its current version.",
  not_a_webhook_workflow: "This workflow has no webhook trigger.",
  too_many_requests: "Too many requests: wait a few seconds.",
  bootstrap_running: "An installation is already running on this node.",
  needs_root: "The SSH account must be root or have passwordless sudo.",
  unsupported_arch: "Unsupported CPU architecture: the agent runs on amd64 and arm64.",
  systemd_required: "The agent needs a systemd host.",
  upload_failed: "Copying the agent to the node failed.",
  install_failed: "Installing the agent service failed: see the audit log.",
  uninstall_failed: "Removing the agent failed.",
  remote_command_failed: "A command on the node failed.",
  not_enrolled: "This agent is not enrolled.",
  ssh_no_ssh_capability: "This node has no SSH capability: it is needed to install the agent.",
  ssh_unreachable: "The node is not reachable over SSH.",
  ssh_auth_failed: "SSH authentication failed: check the node's credential.",
  ssh_host_key_mismatch: "The node's SSH host key changed: reset the pin in Host keys if expected.",
  ssh_no_credential: "The SSH capability has no credential.",
  // containers
  command_not_executable: "This command uses shell syntax (pipes, redirects, ;, &&, $). Only a single program with arguments can run on a node.",
  no_command: "The action has no command to run.",
  exec_not_allowed: "This node's agent does not allow commands. Reinstall it with 'Allow commands' enabled.",
  exec_timeout: "The command did not finish in time and was stopped.",
  exec_unavailable: "The command could not be started on the node (is the program installed?).",
  not_approved: "Only approved actions can run. Approve it first.",
  diagnosis_not_ready: "The diagnosis is not finished yet.",
  too_many_streams: "The node is already running too many commands. Try again shortly.",
  ai_not_configured: "The AI Copilot is off: set JANUS_AI_BASE_URL and JANUS_AI_MODEL.",
  ai_timeout: "The AI model did not answer in time. Raise JANUS_AI_TIMEOUT_S or try a faster model.",
  ai_unreachable: "The AI endpoint cannot be reached from the server.",
  ai_http_error: "The AI endpoint answered with an error (check the model name and the key).",
  ai_bad_response: "The AI endpoint answered in an unexpected format.",
  ai_route_exhausted: "Every model on the route failed. See Settings → AI providers → Health for why.",
  ai_context_too_long: "The conversation is too long for the models on the route. Start a new chat.",
  route_not_found: "That route or model does not exist any more.",
  mcp_disabled: "Copilot tools are off: enable them in Settings → Copilot tools (and add deploy/compose.mcp.yaml to the stack).",
  operate_busy: "The assistant is still working on the previous message.",
  no_reachable_server: "None of the chosen servers can be reached by the tools (check the credential or the jump host).",
  server_restarted: "The server restarted while this was running. Check the servers, then ask again.",
  invalid_prompt: "Describe what you want in a few words (up to 4000 characters).",
  compose_too_large: "The Compose file is too large (limit 256 KB).",
  stack_exists: "A stack with this name already exists on the host.",
  no_compose_file: "This stack has no Compose file on the host that Janus-Ops can read.",
  not_a_backup_check: "This is not a backup check.",
  invalid_model_output: "The model answer was not a usable diagnosis. Try again.",
  agent_offline: "The node's agent is not connected.",
  teardown_failed: "The stack could not be taken down on the node, so it was kept. See the agent and Docker logs.",
  agent_outdated: "The node's agent is too old for this: reinstall it from the node page (Reinstall / upgrade).",
  docker_not_allowed: "The agent's local policy does not allow Docker: reinstall it with “Allow Docker”.",
  docker_unavailable: "Docker is not running on the node (or its socket is not reachable).",
  no_docker_capability: "This node has no Docker capability.",
  agent_timeout: "The agent did not answer in time.",
  agent_disconnected: "The agent disconnected.",
  invalid_command: "Invalid command.",
  // monitoring
  node_required: "Choose a node.",
  check_exists: "This node already has a check with that name.",
  problem_closed: "The problem is already closed.",
  target_not_found: "The node, check or group no longer exists.",
  secret_required: "This channel needs its secret (token or URL).",
  kind_fixed: "The kind of a channel cannot change: create a new one.",
  channel_not_found: "The channel no longer exists.",
  // environments and scope
  environment_exists: "An environment with this name already exists.",
  environment_in_use: "Nodes still use this environment: move them first.",
  out_of_scope: "That would put the node outside your own scope.",
  label_required: "The label cannot be empty.",
  // proxmox
  no_proxmox_capability: "This node has no Proxmox capability.",
  no_credential: "The Proxmox capability has no credential.",
  pve_unreachable: "The Proxmox API is not reachable (port 8006).",
  pve_timeout: "The Proxmox API did not answer in time.",
  pve_auth_failed: "Proxmox refused the credential: check user, realm and password or token.",
  pve_tfa_required: "This Proxmox user has two-factor authentication: use an API token instead.",
  pve_forbidden: "The Proxmox user lacks the privilege for this.",
  pve_console_failed: "Opening the Proxmox console failed.",
  invalid_node: "Invalid Proxmox node name.",
  invalid_snapshot: "Snapshot names start with a letter: letters, digits, - and _ (2-40).",
  invalid_target: "Invalid console target.",
  same_node: "The guest is already on that node.",
  credential_unreadable: "The credential cannot be decrypted.",
  invalid_ram: "Invalid memory size: write it like 1GB, 16GB or 512MB (128 MB to 4 TB).",
  invalid_disk: "Invalid disk size: write it like 20, 32GB or 1TB (at least 1 GB).",
  invalid_ip: "Invalid IPv4 address: use dhcp, or an address such as 192.168.1.50/24.",
  invalid_gateway: "The gateway must be a different address inside the same network as the IP.",
  invalid_dns: "DNS servers must be IP addresses, separated by commas or spaces.",
  invalid_ssh_key: "The SSH key must be a public key (ssh-ed25519 …, ssh-rsa …).",
  vmid_in_use: "That VM ID is already in use.",
  image_not_found: "That image is not on this node any more: reload the list.",
  storage_not_usable: "That storage cannot hold VM disks on this node.",
  node_not_online: "That Proxmox node is not online.",
  ci_user_required: "Sudo without password needs a user: fill in the User field (lowercase letters, digits, - and _).",
  invalid_yaml: "That is not a valid cloud-config YAML file.",
  yaml_too_large: "The YAML file is too large (256 KB at most).",
  invalid_profile: "The profile has an invalid value.",
  unknown_block: "Unknown profile block.",
  profile_not_found: "That cloud-init profile no longer exists.",
  snippets_storage_required: "Choose a storage with the content type Snippets for the cloud-init file.",
  no_ssh_for_node: "The cloud-init file is written over SSH: give this Proxmox node the SSH capability in the inventory.",
  snippet_write_failed: "The cloud-init file could not be written on the node (is the Snippets folder writable?).",
};

export function message(code: string, retryAfter?: number): string {
  if (code === "too_many_attempts") {
    const minutes = Math.ceil((retryAfter ?? 60) / 60);
    return `Too many failed attempts. Try again in ${minutes} minute${minutes === 1 ? "" : "s"}.`;
  }
  if (code.startsWith("unknown_role:")) return `Unknown role: ${code.slice(13)}.`;
  const colon = code.indexOf(":");
  const prefix = colon > 0 ? code.slice(0, colon) : code;
  const rest = colon > 0 ? code.slice(colon + 1) : undefined;
  const DETAILED: Record<string, string> = {
    invalid_secret: "Invalid secret",
    invalid_username: "User name format",
    unknown_group: "Unknown group",
    credential_required: "A credential is required for capability",
    credential_kind_mismatch: "The credential type does not fit capability",
    credential_not_used: "No credential is used by capability",
    invalid_config: "Invalid setting",
    unknown_environment: "Unknown environment",
    unknown_parent: "The parent node does not exist",
    unknown_credential: "The credential does not exist",
    unknown_column: "Unknown column",
    missing_column: "The file needs the column",
    invalid: "Invalid value in",
    duplicate_in_file: "The name is already used by a row above",
    invalid_macro: "A macro value does not fit",
    unknown_macro: "This template has no macro",
    invalid_compose: "Invalid Compose file",
    compose_failed: "Compose failed",
    compose_up_failed: "docker compose up failed",
    compose_write_failed: "The file could not be written",
    compose_unreadable: "The Compose file could not be read",
    pull_failed: "Image pull failed",
    proxmox_unavailable: "Proxmox cannot be read",
    pve_error: "Proxmox",
    pve_forbidden: "Proxmox permission",
    pve_console_failed: "Proxmox console",
  };
  if (prefix === "invalid_provider" && rest) return `${rest}.`;
  if (rest !== undefined && DETAILED[prefix]) return `${DETAILED[prefix]}: ${rest}.`;
  if (code.startsWith("unknown_permission:")) return `Unknown permission: ${code.slice(19)}.`;
  return MESSAGES[code] ?? `Request failed (${code}).`;
}

export type Resource<T> = {
  data: T | null;
  error: string | null;
  /** A request is in flight (first load, a changed path, or a reload()). The old data stays. */
  loading: boolean;
  /** Fetch again (e.g. after a change). */
  reload: () => void;
};

/** GET `path` on mount and on every reload(); ignores responses of stale requests.
 * A null path reads nothing (there is nothing to ask for yet): data and error stay null. */
export function useResource<T>(path: string | null): Resource<T> {
  const [version, setVersion] = useState(0);
  const [state, setState] = useState<{ data: T | null; error: string | null; key: string }>({
    data: null,
    error: null,
    key: "",
  });

  useEffect(() => {
    if (path === null) return;
    let cancelled = false;
    void api<T>(path).then((r) => {
      if (cancelled) return;
      const key = `${path}#${version}`;
      setState(r.ok ? { data: r.data, error: null, key } : { data: null, error: message(r.code), key });
    });
    return () => {
      cancelled = true;
    };
  }, [path, version]);

  const reload = useCallback(() => setVersion((v) => v + 1), []);
  const loading = path !== null && state.key !== `${path}#${version}`;
  return { ...(path === null ? { data: null, error: null } : { data: state.data, error: state.error }), loading, reload };
}
