/** Cloud-init profiles of the Proxmox deploy (backend /api/v1/proxmox/ci-profiles). */

export type Family = "debian" | "rhel";

export type WriteFile = { path: string; content?: string; permissions?: string; owner?: string; append?: boolean };

export type Blocks = {
  sudo: { enabled: boolean };
  ssh_password: { enabled: boolean };
  guest_agent: { enabled: boolean };
  keyboard: { enabled: boolean; layout: string };
  dns: { enabled: boolean; servers: string[] };
  proxy: { enabled: boolean; url: string; no_proxy: string };
  ca_certs: { enabled: boolean; certs: string[] };
  custom: { enabled: boolean; write_files: WriteFile[]; runcmd: string[]; extra: Record<string, unknown> };
};

export type BlockName = keyof Blocks;

export type CiProfile = {
  id: string;
  name: string;
  description: string;
  family: Family;
  blocks: Blocks;
  updated_at: string;
};

export type ParsedYaml = { blocks: Blocks; family: Family; notes: string[] };

export const BLOCKS: { name: BlockName; label: string; hint: string }[] = [
  { name: "sudo", label: "Sudo without password", hint: "The user of the deploy form gets ALL=(ALL) NOPASSWD:ALL" },
  { name: "ssh_password", label: "SSH with password", hint: "Allows password login and restarts sshd; the password does not expire" },
  { name: "guest_agent", label: "Guest agent", hint: "Installs and starts qemu-guest-agent: Proxmox then sees the IP and can shut the VM down cleanly" },
  { name: "keyboard", label: "Keyboard layout", hint: "Console and X11 layout" },
  { name: "dns", label: "DNS servers", hint: "systemd-resolved (Debian, Ubuntu) or NetworkManager (Rocky, CentOS)" },
  { name: "proxy", label: "Proxy", hint: "Environment, shell, systemd and the package manager (apt or dnf)" },
  { name: "ca_certs", label: "CA certificates", hint: "Added to the system trust store" },
  { name: "custom", label: "Custom", hint: "Commands, files and other cloud-config keys that were not recognised" },
];

export const FAMILY_LABEL: Record<Family, string> = {
  debian: "Debian / Ubuntu",
  rhel: "RHEL / Rocky / CentOS",
};

export function emptyBlocks(): Blocks {
  return {
    sudo: { enabled: false },
    ssh_password: { enabled: false },
    guest_agent: { enabled: false },
    keyboard: { enabled: false, layout: "it" },
    dns: { enabled: false, servers: [] },
    proxy: { enabled: false, url: "", no_proxy: "" },
    ca_certs: { enabled: false, certs: [] },
    custom: { enabled: false, write_files: [], runcmd: [], extra: {} },
  };
}

/** A family guess from the name of the image: Rocky, CentOS, Alma and Fedora are RHEL. */
export function familyOfImage(name: string): Family {
  return /rocky|centos|alma|rhel|fedora|oracle/i.test(name) ? "rhel" : "debian";
}

/** Names of the blocks that are on. */
export function enabledBlocks(b: Blocks): BlockName[] {
  return BLOCKS.map((x) => x.name).filter((n) => b[n].enabled);
}

/** The custom block as the editor shows it: write_files and the other keys as one JSON text. */
export function customJson(c: Blocks["custom"]): string {
  const doc: Record<string, unknown> = { ...(c.write_files.length ? { write_files: c.write_files } : {}), ...c.extra };
  return Object.keys(doc).length ? JSON.stringify(doc, null, 2) : "";
}

/** The inverse of customJson; null when the text is not a JSON object. */
export function parseCustomJson(text: string): { write_files: WriteFile[]; extra: Record<string, unknown> } | null {
  if (!text.trim()) return { write_files: [], extra: {} };
  try {
    const doc: unknown = JSON.parse(text);
    if (typeof doc !== "object" || doc === null || Array.isArray(doc)) return null;
    const { write_files, ...extra } = doc as Record<string, unknown>;
    if (write_files !== undefined && !Array.isArray(write_files)) return null;
    return { write_files: (write_files ?? []) as WriteFile[], extra };
  } catch {
    return null;
  }
}
