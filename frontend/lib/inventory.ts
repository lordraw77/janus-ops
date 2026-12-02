/** Inventory and vault types shared by the console pages. */

export type Credential = {
  id: string;
  name: string;
  kind: string;
  username: string | null;
  description: string | null;
  public_info: { key_type?: string; fingerprint?: string; external?: string; field?: string };
  used_by: { node_id: string; node_name: string; capability: string }[];
  created_at: string;
  updated_at: string;
};

export const KIND_LABELS: Record<string, string> = {
  ssh_key: "SSH private key",
  ssh_password: "SSH password",
  sudo_password: "sudo password",
  proxmox_token: "Proxmox API token",
  proxmox_password: "Proxmox user + password",
  fritzbox_password: "FRITZ!Box user + password",
  postgres_password: "PostgreSQL role + password",
  git_token: "Git user + token or password (https)",
  rdp_password: "RDP (Windows / xrdp) user + password",
  docker_registry: "Docker registry",
  snmp_v3: "SNMPv3",
  notification_secret: "Notification secret",
  generic: "Generic secret",
};

export type CapabilityKind = "ssh" | "agent" | "proxmox" | "docker" | "snmp" | "rdp";

export type Capability = {
  kind: CapabilityKind;
  enabled: boolean;
  config: Record<string, unknown>;
  credential: { id: string; name: string; kind: string } | null;
};

/** A service of a node (what it runs that is read over the network): see ServicesEditor. */
export type NodeService = {
  id: string;
  kind: string;
  name: string;
  enabled: boolean;
  config: Record<string, unknown>;
  credential: { id: string; name: string; kind: string } | null;
};

export type InventoryNode = {
  id: string;
  name: string;
  address: string;
  environment: string;
  parent: { id: string; name: string } | null;
  description: string | null;
  tags: string[];
  groups: string[];
  capabilities: Capability[];
  services: NodeService[];
  agent: AgentSummary | null;
  created_at: string;
  updated_at: string;
};

/** The agent of a node: what runs (version, architecture) and where it is installed. */
export type AgentSummary = {
  version: string | null;
  arch: string | null;
  revoked: boolean;
  install_path: string;
};

export type Group = {
  id: string;
  name: string;
  description: string | null;
  ansible_vars: Record<string, unknown>;
  node_count: number;
};

export type Tag = { id: string; name: string; node_count: number };

/** Capability -> label, accepted credential kinds (empty = none), credential required. */
export const CAPABILITIES: Record<CapabilityKind, { label: string; credentials: string[]; required: boolean }> = {
  ssh: { label: "SSH target", credentials: ["ssh_key", "ssh_password"], required: true },
  agent: { label: "Janus agent", credentials: [], required: false },
  proxmox: { label: "Proxmox node", credentials: ["proxmox_token", "proxmox_password"], required: true },
  docker: { label: "Docker host", credentials: [], required: false },
  snmp: { label: "SNMP device", credentials: ["snmp_v3", "generic"], required: true },
  rdp: { label: "Remote desktop (RDP)", credentials: ["rdp_password"], required: true },
};

