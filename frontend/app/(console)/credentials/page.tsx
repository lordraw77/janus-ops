"use client";

import { Copy, Eye, KeyRound, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useMemo, useState } from "react";

import { FilterBar } from "@/components/FilterBar";
import { SortTh } from "@/components/SortTh";
import { Alert, Button, Card, Field, Loading, Modal, Select, TextInput } from "@/components/ui";
import { api, message, useResource } from "@/lib/api";
import { RequirePermission, useAuth } from "@/lib/auth";
import { type Credential, KIND_LABELS } from "@/lib/inventory";
import { type Getters, useSortedRows } from "@/lib/sort";

const USERNAME_HINT: Record<string, string> = {
  ssh_key: "Default SSH user, e.g. root",
  ssh_password: "SSH user",
  proxmox_token: "Token id, e.g. root@pam!janus",
  proxmox_password: "User with realm, e.g. root@pam or admin@pve",
  fritzbox_password: "FRITZ!Box user, e.g. janus",
  postgres_password: "PostgreSQL role, e.g. janus_monitor",
  docker_registry: "Registry user",
  snmp_v3: "SNMPv3 user",
};

const SECRET_LABEL: Record<string, string> = {
  ssh_key: "Private key (OpenSSH or PEM)",
  proxmox_token: "Token secret",
  proxmox_password: "Password",
  fritzbox_password: "Password of the FRITZ!Box user",
  postgres_password: "Password of the PostgreSQL role",
  generic: "Secret (e.g. SNMP v2c community)",
  snmp_v3: "Authentication passphrase (8+ characters)",
};

type Dialog =
  | { kind: "create" }
  | { kind: "secret"; cred: Credential }
  | { kind: "edit"; cred: Credential }
  | { kind: "reveal"; cred: Credential }
  | null;

const REVEAL_SECONDS = 30;

/** The secret in clear for a few seconds. Opening it is audited; it is cleared when the dialog closes. */
function RevealDialog({ cred, onClose }: { cred: Credential; onClose: () => void }) {
  const [value, setValue] = useState<{ username: string | null; secret: string; passphrase: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [left, setLeft] = useState(REVEAL_SECONDS);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void api<{ username: string | null; secret: string; passphrase: string | null }>(`/credentials/${cred.id}/reveal`, { method: "POST" }).then((r) => {
      if (cancelled) return;
      if (r.ok) setValue(r.data);
      else setError(message(r.code));
    });
    return () => {
      cancelled = true;
    };
  }, [cred.id]);

  // it hides itself: a secret left on a screen is the risk
  useEffect(() => {
    if (!value) return;
    const timer = setInterval(() => setLeft((n) => n - 1), 1000);
    return () => clearInterval(timer);
  }, [value]);
  useEffect(() => {
    if (left <= 0) onClose();
  }, [left, onClose]);

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard blocked: the value is on screen */
    }
  }

  const multiline = (value?.secret ?? "").includes("\n");
  return (
    <Modal title={`Secret of ${cred.name}`} onClose={onClose}>
      <div className="space-y-3">
        {error && <Alert>{error}</Alert>}
        {!value && !error && <Loading label="Reading the secret…" />}
        {value && (
          <>
            {value.username && (
              <Field label="User">
                <TextInput readOnly value={value.username} className="font-mono" />
              </Field>
            )}
            <Field label={KIND_LABELS[cred.kind] ?? "Secret"}>
              {multiline ? (
                <pre className="max-h-56 overflow-auto rounded-md border border-line bg-canvas p-2 font-mono text-xs">{value.secret}</pre>
              ) : (
                <TextInput readOnly value={value.secret} className="font-mono" onFocus={(e) => e.currentTarget.select()} />
              )}
            </Field>
            {value.passphrase && (
              <Field label="Passphrase">
                <TextInput readOnly value={value.passphrase} className="font-mono" onFocus={(e) => e.currentTarget.select()} />
              </Field>
            )}
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-fg-muted">Hides in {left}s. This view was recorded in the audit log.</span>
              <div className="flex gap-2">
                <Button onClick={() => void copy(value.secret)}>
                  <Copy className="h-3 w-3" aria-hidden /> {copied ? "Copied" : "Copy"}
                </Button>
                <Button onClick={onClose}>Close</Button>
              </div>
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}

function SecretFields({
  kind,
  secret,
  passphrase,
  onSecret,
  onPassphrase,
}: {
  kind: string;
  secret: string;
  passphrase: string;
  onSecret: (v: string) => void;
  onPassphrase: (v: string) => void;
}) {
  return (
    <>
      <Field label={SECRET_LABEL[kind] ?? "Secret"} hint="Stored encrypted. It is never shown again.">
        {kind === "ssh_key" ? (
          <textarea
            required
            rows={6}
            spellCheck={false}
            value={secret}
            onChange={(e) => onSecret(e.target.value)}
            placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
            className="w-full rounded border border-line bg-canvas px-3 py-1.5 font-mono text-[11px] outline-none focus:border-primary"
          />
        ) : (
          <TextInput type="password" autoComplete="new-password" required value={secret} onChange={(e) => onSecret(e.target.value)} />
        )}
      </Field>
      {kind === "ssh_key" && (
        <Field label="Key passphrase" hint="Only if the key is encrypted">
          <TextInput type="password" autoComplete="off" value={passphrase} onChange={(e) => onPassphrase(e.target.value)} />
        </Field>
      )}
      {kind === "snmp_v3" && (
        <Field label="Privacy passphrase" hint="8+ characters; encrypts the SNMP traffic">
          <TextInput type="password" autoComplete="new-password" required value={passphrase} onChange={(e) => onPassphrase(e.target.value)} />
        </Field>
      )}
    </>
  );
}

function CreateDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [kind, setKind] = useState("ssh_key");
  const [name, setName] = useState("");
  const [username, setUsername] = useState("");
  const [description, setDescription] = useState("");
  const [secret, setSecret] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [external, setExternal] = useState<{ enabled: boolean; prefixes: string[] } | null>(null);
  const [byRef, setByRef] = useState(false);
  const [mount, setMount] = useState("secret");
  const [path, setPath] = useState("");
  const [field, setField] = useState("secret");
  const [passField, setPassField] = useState("");
  useEffect(() => {
    void api<{ enabled: boolean; prefixes: string[] }>("/credentials/external/config").then((r) => r.ok && setExternal(r.data));
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const common = { kind, name: name.trim(), username: username.trim() || null, description: description.trim() || null };
    const r = byRef
      ? await api("/credentials/external", {
          method: "POST",
          body: { ...common, mount: mount.trim(), path: path.trim(), field: field.trim() || "secret", passphrase_field: passField.trim() || null },
        })
      : await api("/credentials", {
          method: "POST",
          body: { ...common, secret, passphrase: (kind === "ssh_key" || kind === "snmp_v3") && passphrase ? passphrase : null },
        });
    setBusy(false);
    if (!r.ok) return setError(message(r.code));
    onDone();
  }

  return (
    <Modal title="New credential" onClose={onClose}>
      <form onSubmit={submit} className="space-y-3">
        <Field label="Type">
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value)}
            className="w-full rounded border border-line bg-canvas px-3 py-1.5 text-sm outline-none focus:border-primary"
          >
            {Object.entries(KIND_LABELS).map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Name">
          <TextInput autoFocus required value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. prod-root-key" />
        </Field>
        <Field label="Username" hint={USERNAME_HINT[kind]}>
          <TextInput value={username} onChange={(e) => setUsername(e.target.value)} />
        </Field>
        {external?.enabled && (
          <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={byRef} onChange={(e) => setByRef(e.target.checked)} />
            By reference: the secret already lives in the secret manager (read-only, never copied here)
          </label>
        )}
        {byRef ? (
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <Field label="Mount">
                <TextInput required value={mount} onChange={(e) => setMount(e.target.value)} />
              </Field>
              <Field label="Path" hint={`Allowed: ${external?.prefixes.join(", ")}`}>
                <TextInput required value={path} onChange={(e) => setPath(e.target.value)} placeholder="shared/nas" />
              </Field>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Field with the secret">
                <TextInput required value={field} onChange={(e) => setField(e.target.value)} />
              </Field>
              <Field label="Field with the passphrase" hint="SSH keys and SNMPv3, optional">
                <TextInput value={passField} onChange={(e) => setPassField(e.target.value)} />
              </Field>
            </div>
          </div>
        ) : (
          <SecretFields kind={kind} secret={secret} passphrase={passphrase} onSecret={setSecret} onPassphrase={setPassphrase} />
        )}
        <Field label="Description">
          <TextInput value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        {error && <Alert>{error}</Alert>}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim() || (byRef ? !path.trim() : !secret)}>
            Save
          </Button>
        </div>
      </form>
    </Modal>
  );
}

function ReplaceSecretDialog({ cred, onClose, onDone }: { cred: Credential; onClose: () => void; onDone: () => void }) {
  const [secret, setSecret] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function submit(e: FormEvent) {
    e.preventDefault();
    const r = await api(`/credentials/${cred.id}/secret`, {
      method: "PUT",
      body: { secret, passphrase: (cred.kind === "ssh_key" || cred.kind === "snmp_v3") && passphrase ? passphrase : null },
    });
    if (!r.ok) return setError(message(r.code));
    onDone();
  }
  return (
    <Modal title={`Replace secret of ${cred.name}`} onClose={onClose}>
      <form onSubmit={submit} className="space-y-3">
        <SecretFields kind={cred.kind} secret={secret} passphrase={passphrase} onSecret={setSecret} onPassphrase={setPassphrase} />
        {cred.used_by.length > 0 && (
          <p className="text-xs text-fg-secondary">Used by {cred.used_by.length} node(s): the new secret applies to all.</p>
        )}
        {error && <Alert>{error}</Alert>}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={!secret}>
            Replace
          </Button>
        </div>
      </form>
    </Modal>
  );
}

function EditDialog({ cred, onClose, onDone }: { cred: Credential; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState(cred.name);
  const [username, setUsername] = useState(cred.username ?? "");
  const [description, setDescription] = useState(cred.description ?? "");
  const [error, setError] = useState<string | null>(null);
  async function submit(e: FormEvent) {
    e.preventDefault();
    const r = await api(`/credentials/${cred.id}`, {
      method: "PATCH",
      body: { name: name.trim(), username: username.trim() || null, description: description.trim() || null },
    });
    if (!r.ok) return setError(message(r.code));
    onDone();
  }
  return (
    <Modal title={`Edit ${cred.name}`} onClose={onClose}>
      <form onSubmit={submit} className="space-y-3">
        <Field label="Name">
          <TextInput required value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Username" hint={USERNAME_HINT[cred.kind]}>
          <TextInput value={username} onChange={(e) => setUsername(e.target.value)} />
        </Field>
        <Field label="Description">
          <TextInput value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        {error && <Alert>{error}</Alert>}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={!name.trim()}>
            Save
          </Button>
        </div>
      </form>
    </Modal>
  );
}

const CRED_SORT: Getters<Credential> = {
  name: (c) => c.name,
  kind: (c) => KIND_LABELS[c.kind] ?? c.kind,
  username: (c) => c.username,
  key: (c) => c.public_info.key_type,
  used: (c) => c.used_by.length,
  updated: (c) => c.updated_at,
};

function CredentialsList() {
  const { can } = useAuth();
  const manage = can("credentials.manage");
  const reveal = can("credentials.reveal");
  const { data, error, reload } = useResource<Credential[]>("/credentials");
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [host, setHost] = useState("");
  const hosts = useMemo(() => [...new Set((data ?? []).flatMap((c) => c.used_by.map((u) => u.node_name)))].sort(), [data]);
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (data ?? []).filter(
      (c) =>
        (!needle || [c.name, c.username ?? "", c.description ?? ""].some((v) => v.toLowerCase().includes(needle))) &&
        (!kind || c.kind === kind) &&
        (!host || c.used_by.some((u) => u.node_name === host)),
    );
  }, [data, q, kind, host]);
  const { sorted, sort, toggle } = useSortedRows(shown, CRED_SORT);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  function done() {
    setDialog(null);
    reload();
  }

  async function remove(c: Credential) {
    if (!window.confirm(`Delete credential "${c.name}"? This cannot be undone.`)) return;
    const r = await api(`/credentials/${c.id}`, { method: "DELETE" });
    setActionError(r.ok ? null : message(r.code));
    reload();
  }

  return (
    <div className="space-y-4">
      <h1 className="flex items-center gap-2 text-lg font-semibold">
        <KeyRound className="h-5 w-5 text-primary" aria-hidden /> Credentials
      </h1>
      <Card
        title="Vault"
        actions={
          manage ? (
            <Button variant="primary" onClick={() => setDialog({ kind: "create" })}>
              <Plus className="h-3.5 w-3.5" aria-hidden /> New credential
            </Button>
          ) : null
        }
      >
        <p className="mb-3 text-xs text-fg-secondary">
          Secrets are encrypted (AES-256-GCM, one key per credential) and write-only: nobody can
          read them back from the UI or the API. Janus-Ops uses them server-side to reach your
          nodes; private keys never reach the browser.
        </p>
        {(error || actionError) && <Alert>{error ?? actionError}</Alert>}
        {data && data.length === 0 && <p className="text-sm text-fg-muted">No credentials yet.</p>}
        {data && data.length > 0 && (
          <FilterBar>
            <Field label="Search">
              <TextInput placeholder="Name, user, description" value={q} onChange={(e) => setQ(e.target.value)} />
            </Field>
            <Field label="Type">
              <Select value={kind} onChange={(e) => setKind(e.target.value)}>
                <option value="">All types</option>
                {[...new Set(data.map((c) => c.kind))].map((k) => (
                  <option key={k} value={k}>
                    {KIND_LABELS[k] ?? k}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Used by host">
              <Select value={host} onChange={(e) => setHost(e.target.value)}>
                <option value="">Any host</option>
                {hosts.map((h) => (
                  <option key={h} value={h}>
                    {h}
                  </option>
                ))}
              </Select>
            </Field>
          </FilterBar>
        )}
        {data && data.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-line text-fg-muted">
                <tr>
                  <SortTh label="Name" col="name" sort={sort} onSort={toggle} />
                  <SortTh label="Type" col="kind" sort={sort} onSort={toggle} />
                  <SortTh label="Username" col="username" sort={sort} onSort={toggle} />
                  <SortTh label="Key" col="key" sort={sort} onSort={toggle} />
                  <SortTh label="Used by" col="used" sort={sort} onSort={toggle} />
                  <SortTh label="Updated" col="updated" sort={sort} onSort={toggle} />
                  <th />
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {sorted.map((c) => (
                  <tr key={c.id}>
                    <td className="py-2 pr-3">
                      <div className="font-semibold">{c.name}</div>
                      {c.description && <div className="text-[11px] text-fg-muted">{c.description}</div>}
                    </td>
                    <td className="py-2 pr-3">{KIND_LABELS[c.kind] ?? c.kind}</td>
                    <td className="py-2 pr-3 font-mono">{c.username ?? ""}</td>
                    <td className="py-2 pr-3 font-mono text-[11px] text-fg-secondary">
                      {c.public_info.key_type && (
                        <>
                          <div>{c.public_info.key_type}</div>
                          <div className="text-fg-muted">{c.public_info.fingerprint}</div>
                        </>
                      )}
                    </td>
                    <td className="py-2 pr-3">
                      {c.used_by.length ? c.used_by.map((u) => `${u.node_name} (${u.capability})`).join(", ") : (
                        <span className="text-fg-muted">unused</span>
                      )}
                    </td>
                    <td className="py-2 pr-3 text-fg-secondary">{new Date(c.updated_at).toLocaleString()}</td>
                    <td className="py-2 text-right">
                      {(manage || reveal) && (
                        <div className="flex justify-end gap-1">
                          {reveal && (
                            <Button onClick={() => setDialog({ kind: "reveal", cred: c })} title="Show the secret (audited)" aria-label={`Show the secret of ${c.name}`}>
                              <Eye className="h-3 w-3" aria-hidden /> Show
                            </Button>
                          )}
                          {manage && (
                            <>
                          <Button disabled={Boolean(c.public_info.external)} onClick={() => setDialog({ kind: "secret", cred: c })} title={c.public_info.external ? "Kept in the secret manager by its owners: rotate it there" : "Replace secret"}>
                            <RefreshCw className="h-3 w-3" aria-hidden /> Secret
                          </Button>
                          <Button onClick={() => setDialog({ kind: "edit", cred: c })} aria-label={`Edit ${c.name}`}>
                            <Pencil className="h-3 w-3" aria-hidden />
                          </Button>
                          <Button variant="danger" onClick={() => void remove(c)} aria-label={`Delete ${c.name}`}>
                            <Trash2 className="h-3 w-3" aria-hidden />
                          </Button>
                            </>
                          )}
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      {dialog?.kind === "create" && <CreateDialog onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === "secret" && <ReplaceSecretDialog cred={dialog.cred} onClose={() => setDialog(null)} onDone={done} />}
      {dialog?.kind === "reveal" && <RevealDialog cred={dialog.cred} onClose={() => setDialog(null)} />}
      {dialog?.kind === "edit" && <EditDialog cred={dialog.cred} onClose={() => setDialog(null)} onDone={done} />}
    </div>
  );
}

export default function CredentialsPage() {
  return (
    <RequirePermission permission="inventory.read">
      <CredentialsList />
    </RequirePermission>
  );
}
