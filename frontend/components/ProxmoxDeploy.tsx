"use client";

import { Rocket } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Alert, Button, Card, Field, Loading, Select, TextInput } from "@/components/ui";
import { formatBytes } from "@/lib/agents";
import { api, message, useResource } from "@/lib/api";
import {
  BLOCKS,
  type BlockName,
  type Blocks,
  type CiProfile,
  FAMILY_LABEL,
  type Family,
  enabledBlocks,
  familyOfImage,
} from "@/lib/ciProfiles";
import { type DeployOptions, type DeployResult, type Overview, type Started, parseMib, pct, recommendNode } from "@/lib/proxmox";

/** Disk sizes: a bare number is GB, as for the memory. */
function parseGib(text: string): number | null {
  const mib = parseMib(text);
  return mib === null ? null : Math.ceil(mib / 1024);
}

function mibLabel(mib: number): string {
  return mib >= 1024 && mib % 1024 === 0 ? `${mib / 1024} GB = ${mib} MB` : `${mib} MB`;
}

export function ProxmoxDeploy({
  clusterKey,
  data,
  onStarted,
  onChanged,
}: {
  clusterKey: string;
  data: Overview;
  onStarted: (s: Started, label: string) => void;
  onChanged: () => void;
}) {
  const [name, setName] = useState("");
  const [ram, setRam] = useState("4GB");
  const [disk, setDisk] = useState("20GB");
  const [cores, setCores] = useState("2");
  const [vmid, setVmid] = useState("");
  const [vmidFree, setVmidFree] = useState<boolean | null>(null);
  const [nodeChoice, setNodeChoice] = useState<string | null>(null);
  const [storageChoice, setStorageChoice] = useState("");
  const [bridgeChoice, setBridgeChoice] = useState("");
  const [imageChoice, setImageChoice] = useState("");
  const [dhcp, setDhcp] = useState(true);
  const [ip, setIp] = useState("");
  const [gateway, setGateway] = useState("");
  const [dns, setDns] = useState("");
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [sshKeys, setSshKeys] = useState("");
  const [start, setStart] = useState(true);
  const [profileId, setProfileId] = useState("");
  const [switches, setSwitches] = useState<Partial<Record<BlockName, boolean>>>({});
  const [familyChoice, setFamilyChoice] = useState<Family | null>(null);
  const [snippetChoice, setSnippetChoice] = useState("");
  const [preview, setPreview] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<DeployResult | null>(null);

  const ramMib = parseMib(ram);
  const diskGib = parseGib(disk);
  const online = data.nodes.filter((n) => n.status === "online");
  const recommended = useMemo(() => recommendNode(data.nodes, ramMib), [data.nodes, ramMib]);
  const node = nodeChoice ?? recommended ?? online[0]?.node ?? null;

  const options = useResource<DeployOptions>(node ? `/proxmox/${clusterKey}/deploy/${node}` : null);
  const opt = options.data;
  const storage = opt?.storages.find((s) => s.storage === storageChoice) ?? opt?.storages[0];
  const bridge = opt?.bridges.find((b) => b.iface === bridgeChoice)?.iface ?? opt?.bridges.find((b) => b.iface === "vmbr0")?.iface ?? opt?.bridges[0]?.iface ?? "vmbr0";
  const image = opt?.images.find((i) => i.source === imageChoice) ?? opt?.images[0];

  const profiles = useResource<CiProfile[]>("/proxmox/ci-profiles");
  const profile = profiles.data?.find((p) => p.id === profileId) ?? null;
  const family: Family = familyChoice ?? profile?.family ?? "debian";
  const effective: Blocks | null = profile
    ? (Object.fromEntries(BLOCKS.map(({ name: n }) => [n, { ...profile.blocks[n], enabled: switches[n] ?? profile.blocks[n].enabled }])) as unknown as Blocks)
    : null;
  const ciOn = effective ? enabledBlocks(effective) : [];
  const snippet = opt?.snippets.find((x) => x.storage === snippetChoice) ?? opt?.snippets[0];
  const imageFamily = image ? familyOfImage(image.name) : null;

  // the first free id, then a check of whatever the user types
  useEffect(() => {
    void api<{ vmid: number }>(`/proxmox/${clusterKey}/nextid`).then((r) => {
      if (r.ok) setVmid((v) => v || String(r.data.vmid));
    });
  }, [clusterKey]);
  useEffect(() => {
    const id = Number(vmid);
    if (!Number.isInteger(id) || id < 100) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      void api<{ free: boolean }>(`/proxmox/${clusterKey}/nextid?vmid=${id}`).then((r) => {
        if (!cancelled) setVmidFree(r.ok ? r.data.free : null);
      });
    }, 400);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [clusterKey, vmid]);

  const vmidNumber = Number(vmid);
  const problems = [
    !name.trim() && "name",
    ramMib === null && "memory",
    diskGib === null && "disk",
    !(Number.isInteger(vmidNumber) && vmidNumber >= 100) && "id",
    vmidFree === false && "id in use",
    !node && "node",
    !storage && "storage",
    !image && "image",
    !dhcp && !ip.trim() && "ip",
    ciOn.includes("sudo") && !user.trim() && "user (needed for sudo)",
    ciOn.length > 0 && !snippet && "cloud-init storage",
  ].filter(Boolean) as string[];

  async function submit() {
    if (!node || !storage || !image || ramMib === null || diskGib === null) return;
    if (!window.confirm(`Create VM ${vmid} “${name}” on ${node}: ${mibLabel(ramMib)} RAM, ${diskGib} GB on ${storage.storage}?`)) return;
    setBusy(true);
    setError(null);
    setResult(null);
    const r = await api<DeployResult>(`/proxmox/${clusterKey}/deploy`, {
      method: "POST",
      body: {
        node,
        vmid: vmidNumber,
        name: name.trim(),
        ram,
        disk,
        cores: Number(cores) || 2,
        storage: storage.storage,
        bridge,
        image: image.source,
        ip: dhcp ? "dhcp" : ip.trim(),
        gateway: dhcp ? null : gateway.trim() || null,
        dns: dns.trim() || null,
        ci_user: user.trim() || null,
        ci_password: password || null,
        ssh_keys: sshKeys.trim() || null,
        start,
        ...(profile && effective
          ? {
              ci_profile: profile.id,
              ci_blocks: Object.fromEntries(BLOCKS.map(({ name: n }) => [n, effective[n].enabled])),
              ci_family: family,
              snippets_storage: snippet?.storage ?? null,
            }
          : {}),
      },
    });
    setBusy(false);
    if (!r.ok) return setError(message(r.code));
    setResult(r.data);
    setPassword("");
    if (r.data.upid) onStarted({ upid: r.data.upid, node: r.data.node }, `VM ${r.data.vmid} (${name.trim()}): start`);
    onChanged();
  }

  return (
    <div className="grid gap-3 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <Card title="1 · Node">
        <p className="mb-2 text-xs text-fg-muted">
          {recommended ? (
            <>
              Suggested: <span className="font-semibold text-fg">{recommended}</span>, the least loaded node that has room for the VM. Click another one to use it instead.
            </>
          ) : (
            "No online node has enough free memory for this VM."
          )}
        </p>
        <ul className="space-y-1.5">
          {data.nodes.map((n) => {
            const memPct = pct(n.mem, n.maxmem);
            const selected = n.node === node;
            const fits = n.status === "online" && n.maxmem !== null && n.mem !== null && n.maxmem - n.mem >= (ramMib ?? 0) * 1048576;
            return (
              <li key={n.node}>
                <button
                  type="button"
                  disabled={n.status !== "online"}
                  onClick={() => setNodeChoice(n.node)}
                  aria-pressed={selected}
                  className={`w-full rounded-md border px-3 py-2 text-left text-xs disabled:opacity-40 ${selected ? "border-primary bg-primary/10" : "border-line hover:border-line-strong"}`}
                >
                  <span className="flex items-center gap-2">
                    <span className="font-semibold">{n.node}</span>
                    {n.node === recommended && <span className="rounded border border-ok/40 bg-ok/15 px-1.5 py-0.5 text-[10px] font-semibold text-ok">suggested</span>}
                    {n.status === "online" && !fits && <span className="rounded border border-warn/40 bg-warn/15 px-1.5 py-0.5 text-[10px] font-semibold text-warn">not enough RAM</span>}
                    <span className="ml-auto font-mono text-fg-muted">{n.status}</span>
                  </span>
                  {n.status === "online" && (
                    <span className="mt-1.5 grid grid-cols-2 gap-3 font-mono text-[11px] text-fg-muted">
                      <span>
                        RAM {n.mem !== null && n.maxmem ? `${formatBytes(n.mem)} / ${formatBytes(n.maxmem)}` : "–"}
                        <Meter value={memPct} />
                      </span>
                      <span>
                        CPU {n.cpu !== null ? `${Math.round(n.cpu * 100)} %` : "–"}
                        <Meter value={n.cpu !== null ? n.cpu * 100 : null} />
                      </span>
                    </span>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      </Card>

      <div className="space-y-3">
        <Card title="2 · Machine">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="VM name" hint="Becomes the hostname: letters, digits and -">
              <TextInput value={name} onChange={(e) => setName(e.target.value)} placeholder="web-01" autoComplete="off" />
            </Field>
            <Field label="VM ID" hint={vmidFree === false ? "Already in use" : vmidFree ? "Free" : "The next free id is filled in"}>
              <TextInput value={vmid} onChange={(e) => setVmid(e.target.value.replace(/\D/g, ""))} inputMode="numeric" aria-invalid={vmidFree === false} />
            </Field>
            <Field label="Memory" hint={ramMib === null ? "Write 1GB, 16GB or 512MB" : `Sent to Proxmox as ${ramMib} MB`}>
              <TextInput value={ram} onChange={(e) => setRam(e.target.value)} placeholder="4GB" />
            </Field>
            <Field label="Disk size" hint={diskGib === null ? "Write 20, 32GB or 1TB" : `${diskGib} GB (the image is grown to this size)`}>
              <TextInput value={disk} onChange={(e) => setDisk(e.target.value)} placeholder="20GB" />
            </Field>
            <Field label="CPU cores">
              <TextInput value={cores} onChange={(e) => setCores(e.target.value.replace(/\D/g, ""))} inputMode="numeric" />
            </Field>
            <Field label="Network bridge">
              <Select value={bridge} onChange={(e) => setBridgeChoice(e.target.value)} disabled={!opt}>
                {(opt?.bridges.length ? opt.bridges : [{ iface: "vmbr0", cidr: null }]).map((b) => (
                  <option key={b.iface} value={b.iface}>
                    {b.iface}
                    {b.cidr ? ` (${b.cidr})` : ""}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
        </Card>

        <Card title="3 · Storage and image">
          {options.error && <Alert>{options.error}</Alert>}
          {!opt && !options.error && <Loading label="Reading storage and images…" />}
          {opt && (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Datastore" hint={storage ? `${formatBytes(storage.avail)} free${storage.ceph ? " · Ceph RBD" : storage.shared ? " · shared" : ""}` : undefined}>
                <Select value={storage?.storage ?? ""} onChange={(e) => setStorageChoice(e.target.value)}>
                  {opt.storages.length === 0 && <option value="">No storage for VM disks on this node</option>}
                  {opt.storages.map((s) => (
                    <option key={s.storage} value={s.storage}>
                      {s.storage} ({s.ceph ? "ceph" : s.type})
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Cloud image (qcow2 / img)" hint={image ? `${image.storage} · ${image.size ? formatBytes(image.size) : "?"} · ${image.via === "volume" ? "volume" : "path (root@pam only)"}` : undefined}>
                <Select value={image?.source ?? ""} onChange={(e) => setImageChoice(e.target.value)}>
                  {opt.images.length === 0 && <option value="">No image found</option>}
                  {opt.images.map((i) => (
                    <option key={i.source} value={i.source}>
                      {i.name} ({i.storage})
                    </option>
                  ))}
                </Select>
              </Field>
              {opt.images_path && !opt.images_path_matched && (
                <div className="sm:col-span-2">
                  <Alert kind="info">
                    JANUS_PVE_IMAGES_PATH is <span className="font-mono">{opt.images_path}</span>, but no storage of this node has that directory: every image of the node is listed.
                  </Alert>
                </div>
              )}
              {opt.images.length === 0 && (
                <div className="sm:col-span-2">
                  <Alert kind="info">
                    Put a cloud image (.qcow2 or .img) in a storage with the content type <span className="font-mono">Import</span> (Datacenter → Storage) or <span className="font-mono">ISO images</span>
                    {opt.images_path ? <>, in <span className="font-mono">{opt.images_path}</span></> : null}.
                  </Alert>
                </div>
              )}
            </div>
          )}
        </Card>

        <Card title="4 · Network and access (cloud-init)">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="sm:col-span-2 flex gap-4 text-xs">
              <label className="flex items-center gap-1.5">
                <input type="radio" checked={dhcp} onChange={() => setDhcp(true)} /> DHCP
              </label>
              <label className="flex items-center gap-1.5">
                <input type="radio" checked={!dhcp} onChange={() => setDhcp(false)} /> Static IP
              </label>
            </div>
            {!dhcp && (
              <>
                <Field label="IP address" hint="With prefix: 192.168.1.50/24 (without, /24)">
                  <TextInput value={ip} onChange={(e) => setIp(e.target.value)} placeholder="192.168.1.50/24" />
                </Field>
                <Field label="Gateway">
                  <TextInput value={gateway} onChange={(e) => setGateway(e.target.value)} placeholder="192.168.1.1" />
                </Field>
              </>
            )}
            <Field label="DNS servers" hint="Optional, separated by commas">
              <TextInput value={dns} onChange={(e) => setDns(e.target.value)} placeholder="1.1.1.1, 9.9.9.9" />
            </Field>
            <Field label="User" hint="Optional: the image default if empty">
              <TextInput value={user} onChange={(e) => setUser(e.target.value)} placeholder="ops" autoComplete="off" />
            </Field>
            <Field label="Password" hint="Optional. Never stored by Janus-Ops or written to the audit log">
              <TextInput type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
            </Field>
            <div className="sm:col-span-2">
              <Field label="SSH public keys" hint="Optional, one per line">
                <textarea
                  value={sshKeys}
                  onChange={(e) => setSshKeys(e.target.value)}
                  rows={3}
                  className="w-full rounded-md border border-line bg-canvas px-3 py-1.5 font-mono text-xs placeholder:text-fg-muted hover:border-line-strong focus:border-primary"
                  placeholder="ssh-ed25519 AAAA… me@laptop"
                />
              </Field>
            </div>
          </div>
        </Card>

        <Card title="5 · Cloud-init profile">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Profile" hint="Proxy, DNS, certificates, sudo… defined in the Cloud-init tab">
              <Select
                value={profileId}
                onChange={(e) => {
                  setProfileId(e.target.value);
                  setSwitches({});
                  setFamilyChoice(null);
                  setPreview(null);
                }}
              >
                <option value="">None</option>
                {(profiles.data ?? []).map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </Select>
            </Field>
            {profile && (
              <Field label="Image family" hint={imageFamily && imageFamily !== family ? `The image looks like ${FAMILY_LABEL[imageFamily]}: check this` : undefined}>
                <Select value={family} onChange={(e) => setFamilyChoice(e.target.value as Family)}>
                  {(Object.keys(FAMILY_LABEL) as Family[]).map((f) => (
                    <option key={f} value={f}>
                      {FAMILY_LABEL[f]}
                    </option>
                  ))}
                </Select>
              </Field>
            )}
            {profile && effective && (
              <div className="space-y-1.5 sm:col-span-2">
                <p className="text-xs font-medium text-fg-secondary">Switch on or off for this VM</p>
                <div className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">
                  {BLOCKS.map(({ name: n, label }) => (
                    <label key={n} className="flex items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        checked={effective[n].enabled}
                        onChange={(e) => {
                          setSwitches((s) => ({ ...s, [n]: e.target.checked }));
                          setPreview(null);
                        }}
                      />
                      {label}
                      {switches[n] !== undefined && switches[n] !== profile.blocks[n].enabled && <span className="text-[10px] text-warn">changed</span>}
                    </label>
                  ))}
                </div>
              </div>
            )}
            {profile && ciOn.length > 0 && (
              <>
                <Field label="Where the cloud-init file goes" hint="A storage with the Snippets content type; written over SSH">
                  <Select value={snippet?.storage ?? ""} onChange={(e) => setSnippetChoice(e.target.value)}>
                    {(opt?.snippets.length ?? 0) === 0 && <option value="">No storage with Snippets on this node</option>}
                    {opt?.snippets.map((x) => (
                      <option key={x.storage} value={x.storage}>
                        {x.storage}
                        {x.shared ? " (shared)" : ""}
                      </option>
                    ))}
                  </Select>
                </Field>
                <div className="flex items-end">
                  <Button
                    onClick={() =>
                      void api<{ yaml: string | null }>("/proxmox/ci-profiles/render", { method: "POST", body: { family, blocks: effective, user: user.trim() || null } }).then((r) =>
                        r.ok ? setPreview(r.data.yaml ?? "(nothing)") : setError(message(r.code)),
                      )
                    }
                  >
                    Preview the YAML
                  </Button>
                </div>
              </>
            )}
            {preview && (
              <pre className="max-h-72 overflow-auto rounded bg-canvas p-2 font-mono text-[11px] leading-snug text-fg-secondary sm:col-span-2">{preview}</pre>
            )}
          </div>
        </Card>

        {error && <Alert>{error}</Alert>}
        {result && (
          <Alert kind={result.ok ? "ok" : "error"}>
            {result.ok ? `VM ${result.vmid} created${result.upid ? " and starting" : ""}.` : `VM ${result.vmid}: the deploy stopped.`}{" "}
            {result.steps.map((s) => `${s.step}: ${s.ok ? "ok" : "failed"}${s.detail ? ` (${s.detail})` : ""}`).join(" · ")}
          </Alert>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-1.5 text-xs">
            <input type="checkbox" checked={start} onChange={(e) => setStart(e.target.checked)} /> Start after creating
          </label>
          <Button variant="primary" className="ml-auto" disabled={busy || problems.length > 0} onClick={() => void submit()} title={problems.length ? `Missing or invalid: ${problems.join(", ")}` : undefined}>
            <Rocket className="h-3 w-3" aria-hidden /> {busy ? "Creating… (importing the image)" : "Create VM"}
          </Button>
        </div>
      </div>
    </div>
  );
}

function Meter({ value }: { value: number | null }) {
  const color = value === null ? "var(--color-offline)" : value >= 90 ? "var(--color-crit)" : value >= 75 ? "var(--color-warn)" : "var(--color-primary)";
  return (
    <span className="mt-0.5 block h-1.5 overflow-hidden rounded-full bg-elevated" role="meter" aria-valuenow={value ?? 0} aria-valuemin={0} aria-valuemax={100}>
      <span className="block h-full rounded-full" style={{ width: `${value ?? 0}%`, background: color }} />
    </span>
  );
}
