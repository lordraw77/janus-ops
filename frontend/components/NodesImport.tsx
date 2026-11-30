"use client";

import { Upload } from "lucide-react";
import { useState } from "react";

import { Alert, Button, Modal, Select } from "@/components/ui";
import { api, message } from "@/lib/api";

type Row = { line: number; name: string; status: "created" | "updated" | "skipped" | "error"; error?: string };
type Report = { dry_run: boolean; created: number; updated: number; skipped: number; error: number; rows: Row[] };

const TEMPLATE = [
  "name,address,environment,description,tags,groups,parent,ssh_credential,ssh_port,ssh_user",
  "web01,10.0.0.11,prod,Front web,web|nginx,lab,gw01,ssh-key,22,root",
  "gw01,10.0.0.1,prod,Gateway,router,,,,,",
].join("\n");

const STATUS_STYLE: Record<Row["status"], string> = {
  created: "text-ok",
  updated: "text-ok",
  skipped: "text-fg-muted",
  error: "text-crit",
};

/** Bulk load of nodes from a CSV file: choose, preview (nothing changes), apply. */
export function NodesImport({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [content, setContent] = useState<string | null>(null);
  const [fileName, setFileName] = useState("");
  const [mode, setMode] = useState<"skip" | "update">("skip");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<Report | null>(null);

  async function load(file: File | undefined) {
    setReport(null);
    setError(null);
    if (!file) return;
    setContent(await file.text());
    setFileName(file.name);
  }

  async function run(dry: boolean) {
    if (content === null) return;
    if (!dry && !window.confirm(`Import the nodes now (${mode === "update" ? "updating the ones that exist" : "skipping the ones that exist"})?`)) return;
    setBusy(true);
    setError(null);
    const r = await api<Report>("/nodes/import", { method: "POST", body: { content, mode, dry_run: dry } });
    setBusy(false);
    if (!r.ok) {
      setReport(null);
      return setError(message(r.code));
    }
    setReport(r.data);
    if (!dry) onDone();
  }

  function template() {
    const url = URL.createObjectURL(new Blob([`${TEMPLATE}\n`], { type: "text/csv" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "janus-nodes-template.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  const applied = report !== null && !report.dry_run;
  return (
    <Modal title="Import nodes from a file" onClose={onClose} wide>
      <div className="space-y-3 text-sm">
        <p className="text-xs text-fg-secondary">
          A CSV file, one node per row, with a header row (comma, semicolon or tab). Columns: <span className="font-mono">name</span> and{" "}
          <span className="font-mono">address</span> are required; optional <span className="font-mono">environment, description, tags, groups, parent,
          ssh_credential, ssh_port, ssh_user</span>. Several tags or groups are separated by <span className="font-mono">|</span>; the parent is another node
          by name (in the file or already here); <span className="font-mono">ssh_credential</span> is the name of a vault credential and adds the SSH
          capability. Each row is imported on its own: one that fails is listed and the rest goes on.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-line bg-elevated px-3 py-1.5 text-xs font-semibold transition-colors hover:border-line-strong focus-within:outline-2">
            <Upload className="h-3.5 w-3.5" aria-hidden /> Choose a file
            <input type="file" accept=".csv,.tsv,.txt,text/csv,text/plain" className="sr-only" onChange={(e) => void load(e.target.files?.[0])} />
          </label>
          <Button onClick={template}>Download a template</Button>
          {fileName && <span className="font-mono text-xs text-fg-secondary">{fileName}</span>}
        </div>
        <label className="flex items-center gap-2 text-xs">
          Nodes that already exist (same name)
          <Select value={mode} onChange={(e) => { setMode(e.target.value as typeof mode); setReport(null); }} className="!w-auto" aria-label="Existing nodes">
            <option value="skip">Leave as they are</option>
            <option value="update">Update with the filled columns</option>
          </Select>
        </label>
        {error && <Alert>{error}</Alert>}
        {report && (
          <>
            <Alert kind={report.error > 0 ? "info" : "ok"}>
              {applied ? "Imported" : "Preview (nothing changed)"}: {report.created} created, {report.updated} updated, {report.skipped} skipped, {report.error} with errors.
            </Alert>
            <div className="max-h-72 overflow-auto rounded-lg border border-line">
              <table className="w-full text-xs">
                <thead className="bg-elevated text-left text-fg-secondary">
                  <tr>
                    <th className="px-2 py-1.5 font-semibold">Line</th>
                    <th className="px-2 py-1.5 font-semibold">Name</th>
                    <th className="px-2 py-1.5 font-semibold">Result</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {report.rows.map((r) => (
                    <tr key={r.line}>
                      <td className="px-2 py-1 font-mono">{r.line}</td>
                      <td className="px-2 py-1 font-mono">{r.name || "—"}</td>
                      <td className={`px-2 py-1 ${STATUS_STYLE[r.status]}`}>{r.error ? message(r.error) : r.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>{applied ? "Close" : "Cancel"}</Button>
          <Button onClick={() => void run(true)} disabled={busy || content === null}>
            Preview
          </Button>
          <Button variant="primary" onClick={() => void run(false)} disabled={busy || content === null || applied}>
            {busy ? "Working…" : "Import"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
