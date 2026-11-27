"use client";

import { Pencil, Plus, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";

import { Alert, Button, Card, Field, Loading, Modal, Select, TextInput } from "@/components/ui";
import { api, message, useResource } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  BLOCKS,
  type BlockName,
  type Blocks,
  type CiProfile,
  FAMILY_LABEL,
  type Family,
  type ParsedYaml,
  customJson,
  emptyBlocks,
  enabledBlocks,
  parseCustomJson,
} from "@/lib/ciProfiles";

type Draft = { id: string | null; name: string; description: string; family: Family; blocks: Blocks; notes: string[] };

const TEXTAREA = "w-full rounded-md border border-line bg-canvas px-3 py-1.5 font-mono text-xs placeholder:text-fg-muted hover:border-line-strong focus:border-primary";

function lines(text: string): string[] {
  return text.split("\n").map((l) => l.trim()).filter(Boolean);
}

/** Profiles of cloud-init settings (sudo, proxy, DNS, CA…) that the deploy form can apply. */
export function CiProfiles() {
  const list = useResource<CiProfile[]>("/proxmox/ci-profiles");
  const { can } = useAuth();
  const manage = can("proxmox.manage");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);

  async function upload(f: File) {
    setError(null);
    setInfo(null);
    const r = await api<ParsedYaml>("/proxmox/ci-profiles/parse", { method: "POST", body: { yaml: await f.text() } });
    if (!r.ok) return setError(message(r.code));
    setDraft({ id: null, name: f.name.replace(/\.(ya?ml|txt)$/i, ""), description: "", family: r.data.family, blocks: r.data.blocks, notes: r.data.notes });
  }

  async function remove(p: CiProfile) {
    if (!window.confirm(`Delete the profile “${p.name}”? VMs already created keep what they received.`)) return;
    const r = await api(`/proxmox/ci-profiles/${p.id}`, { method: "DELETE" });
    if (!r.ok) return setError(message(r.code));
    list.reload();
  }

  const profiles = list.data ?? [];
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <p className="mr-auto max-w-3xl text-xs text-fg-muted">
          A profile is a set of cloud-init settings, each with its own switch, that the <span className="font-semibold">Deploy VM</span> tab can apply to a new VM and switch on or off for that VM.
          Users and passwords are set in the deploy form, not here.
        </p>
        {manage && (
          <>
            <input
              ref={file}
              type="file"
              accept=".yaml,.yml,.txt,text/yaml"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (f) void upload(f);
              }}
            />
            <Button onClick={() => file.current?.click()}>
              <Upload className="h-3 w-3" aria-hidden /> Upload YAML
            </Button>
            <Button variant="primary" onClick={() => setDraft({ id: null, name: "", description: "", family: "debian", blocks: emptyBlocks(), notes: [] })}>
              <Plus className="h-3 w-3" aria-hidden /> New profile
            </Button>
          </>
        )}
      </div>
      {error && <Alert>{error}</Alert>}
      {info && <Alert kind="ok">{info}</Alert>}
      {list.error && <Alert>{list.error}</Alert>}
      {!list.data && !list.error && <Loading label="Loading profiles…" />}
      {list.data && profiles.length === 0 && <p className="text-sm text-fg-muted">No profiles yet. Upload a cloud-config YAML you already use, or start from a new one.</p>}
      {profiles.length > 0 && (
        <Card>
          <table className="w-full text-left text-xs">
            <thead className="text-fg-muted">
              <tr>
                <th className="py-1 pr-3 font-medium">Name</th>
                <th className="py-1 pr-3 font-medium">For</th>
                <th className="py-1 pr-3 font-medium">Switched on</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {profiles.map((p) => (
                <tr key={p.id} className="border-t border-line">
                  <td className="py-2 pr-3">
                    <div className="font-semibold">{p.name}</div>
                    {p.description && <div className="text-fg-muted">{p.description}</div>}
                  </td>
                  <td className="py-2 pr-3 text-fg-secondary">{FAMILY_LABEL[p.family]}</td>
                  <td className="py-2 pr-3">
                    <span className="flex flex-wrap gap-1">
                      {enabledBlocks(p.blocks).map((n) => (
                        <span key={n} className="rounded border border-line bg-elevated px-1.5 py-0.5 text-[11px]">
                          {BLOCKS.find((b) => b.name === n)?.label}
                        </span>
                      ))}
                      {enabledBlocks(p.blocks).length === 0 && <span className="text-fg-muted">nothing</span>}
                    </span>
                  </td>
                  <td className="py-2 text-right">
                    {manage && (
                      <span className="inline-flex gap-1">
                        <Button onClick={() => setDraft({ id: p.id, name: p.name, description: p.description, family: p.family, blocks: p.blocks, notes: [] })}>
                          <Pencil className="h-3 w-3" aria-hidden /> Edit
                        </Button>
                        <Button onClick={() => void remove(p)} aria-label={`Delete ${p.name}`}>
                          <Trash2 className="h-3 w-3" aria-hidden />
                        </Button>
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
      {draft && (
        <ProfileEditor
          draft={draft}
          onClose={() => setDraft(null)}
          onSaved={(name) => {
            setDraft(null);
            setInfo(`Profile “${name}” saved.`);
            list.reload();
          }}
        />
      )}
    </div>
  );
}

function ProfileEditor({ draft, onClose, onSaved }: { draft: Draft; onClose: () => void; onSaved: (name: string) => void }) {
  const [name, setName] = useState(draft.name);
  const [description, setDescription] = useState(draft.description);
  const [family, setFamily] = useState<Family>(draft.family);
  const [blocks, setBlocks] = useState<Blocks>(draft.blocks);
  const [dns, setDns] = useState(draft.blocks.dns.servers.join(", "));
  const [certs, setCerts] = useState(draft.blocks.ca_certs.certs.join("\n\n"));
  const [runcmd, setRuncmd] = useState(draft.blocks.custom.runcmd.join("\n"));
  const [other, setOther] = useState(customJson(draft.blocks.custom));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const set = <K extends BlockName>(k: K, patch: Partial<Blocks[K]>) => setBlocks((b) => ({ ...b, [k]: { ...b[k], ...patch } }));

  async function save() {
    const custom = parseCustomJson(other);
    if (!custom) return setError("“Files and other settings” must be a JSON object.");
    const certList = certs
      .split(/\n\s*\n/)
      .map((c) => c.trim())
      .filter(Boolean);
    const body = {
      name: name.trim(),
      description: description.trim(),
      family,
      blocks: {
        ...blocks,
        dns: { ...blocks.dns, servers: dns.split(/[\s,;]+/).filter(Boolean) },
        ca_certs: { ...blocks.ca_certs, certs: certList },
        custom: { ...blocks.custom, runcmd: lines(runcmd), ...custom },
      },
    };
    setBusy(true);
    setError(null);
    const r = await api<CiProfile>(draft.id ? `/proxmox/ci-profiles/${draft.id}` : "/proxmox/ci-profiles", { method: draft.id ? "PUT" : "POST", body });
    setBusy(false);
    if (!r.ok) return setError(message(r.code));
    onSaved(r.data.name);
  }

  const toggle = (k: BlockName) => {
    const def = BLOCKS.find((b) => b.name === k)!;
    return (
      <label key={k} className="flex items-start gap-2">
        <input type="checkbox" className="mt-0.5" checked={blocks[k].enabled} onChange={(e) => set(k, { enabled: e.target.checked } as Partial<Blocks[typeof k]>)} />
        <span>
          <span className="text-xs font-semibold">{def.label}</span>
          <span className="block text-[11px] text-fg-muted">{def.hint}</span>
        </span>
      </label>
    );
  };

  return (
    <Modal title={draft.id ? "Edit profile" : "New profile"} onClose={onClose} wide>
      <div className="space-y-4">
        {draft.notes.length > 0 && (
          <Alert kind="info">
            Read from the file: {draft.notes.join(" · ")}. Check each block before saving.
          </Alert>
        )}
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Name">
            <TextInput value={name} onChange={(e) => setName(e.target.value)} placeholder="Corporate" autoFocus />
          </Field>
          <Field label="Description">
            <TextInput value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
          <Field label="For" hint="Changes how DNS, keyboard, proxy and SSH are set up">
            <Select value={family} onChange={(e) => setFamily(e.target.value as Family)}>
              {(Object.keys(FAMILY_LABEL) as Family[]).map((f) => (
                <option key={f} value={f}>
                  {FAMILY_LABEL[f]}
                </option>
              ))}
            </Select>
          </Field>
        </div>

        <div className="space-y-3 rounded-md border border-line p-3">
          {toggle("sudo")}
          {toggle("ssh_password")}
          {toggle("guest_agent")}
          {toggle("keyboard")}
          {blocks.keyboard.enabled && (
            <div className="ml-6 max-w-40">
              <Field label="Layout">
                <TextInput value={blocks.keyboard.layout} onChange={(e) => set("keyboard", { layout: e.target.value })} placeholder="it" />
              </Field>
            </div>
          )}
          {toggle("dns")}
          {blocks.dns.enabled && (
            <div className="ml-6 max-w-md">
              <Field label="DNS servers" hint="Separated by commas">
                <TextInput value={dns} onChange={(e) => setDns(e.target.value)} placeholder="10.0.0.2, 10.0.0.3" />
              </Field>
            </div>
          )}
          {toggle("proxy")}
          {blocks.proxy.enabled && (
            <div className="ml-6 grid gap-3 sm:grid-cols-2">
              <Field label="Proxy URL" hint="http://host:port, without user and password">
                <TextInput value={blocks.proxy.url} onChange={(e) => set("proxy", { url: e.target.value })} placeholder="http://proxy.example.net:80" />
              </Field>
              <Field label="No proxy for" hint="Hosts and networks, separated by commas">
                <TextInput value={blocks.proxy.no_proxy} onChange={(e) => set("proxy", { no_proxy: e.target.value })} placeholder="localhost,127.0.0.1,10.0.0.0/8" />
              </Field>
            </div>
          )}
          {toggle("ca_certs")}
          {blocks.ca_certs.enabled && (
            <div className="ml-6">
              <Field label="Certificates (PEM)" hint="Paste each BEGIN/END CERTIFICATE block, with an empty line between them">
                <textarea className={TEXTAREA} rows={6} value={certs} onChange={(e) => setCerts(e.target.value)} />
              </Field>
            </div>
          )}
          {toggle("custom")}
          {(blocks.custom.enabled || runcmd || other) && (
            <div className="ml-6 grid gap-3 sm:grid-cols-2">
              <Field label="Commands" hint="Run once at first boot, one per line">
                <textarea className={TEXTAREA} rows={5} value={runcmd} onChange={(e) => setRuncmd(e.target.value)} />
              </Field>
              <Field label="Files and other settings (JSON)" hint="write_files and any other cloud-config key. Do not put passwords here: profiles are not secret storage">
                <textarea className={TEXTAREA} rows={5} value={other} onChange={(e) => setOther(e.target.value)} />
              </Field>
            </div>
          )}
        </div>

        {error && <Alert>{error}</Alert>}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={busy || !name.trim()} onClick={() => void save()}>
            {busy ? "Saving…" : "Save profile"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
