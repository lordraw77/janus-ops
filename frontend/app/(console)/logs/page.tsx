"use client";

import { ScrollText } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { Alert, Button, Card, Field, Loading, Select, TextInput } from "@/components/ui";
import { api, message, useResource } from "@/lib/api";
import { RequirePermission } from "@/lib/auth";

type Message = {
  id: number;
  received_at: string;
  node_id: string;
  node_name: string;
  source_ip: string;
  severity: number;
  app: string | null;
  message: string;
};
type Status = { enabled: boolean; dropped: number; received: number; keep_days: number | null; size_bytes: number };

const SEVERITIES = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"];
const RANGES = [
  [1, "Last hour"],
  [24, "Last 24 hours"],
  [168, "Last 7 days"],
  [720, "Last 30 days"],
  [87600, "Everything kept"],
] as const;
const PAGE = 200;
const POLL_MS = 5_000;
const HOSTS_MS = 30_000;

const color = (severity: number) => (severity <= 3 ? "text-danger" : severity === 4 ? "text-warn" : "text-fg-muted");

function Receiver({ status }: { status: Status | null }) {
  if (!status) return null;
  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-5 gap-y-1 rounded-lg border border-line bg-surface px-4 py-2.5 text-xs">
      <span className="font-semibold uppercase tracking-wider text-fg-muted">Receiver</span>
      {status.enabled ? (
        <>
          <span className="flex items-center gap-2 text-ok">
            <span className="inline-block h-2 w-2 rounded-full bg-ok" aria-hidden /> listening (UDP and TCP)
          </span>
          {status.dropped > 0 && <span className="font-mono text-warn">{status.dropped} dropped since start</span>}
        </>
      ) : (
        <span className="text-fg-muted">
          off. Add <span className="font-mono">syslog</span> to <span className="font-mono">COMPOSE_PROFILES</span> and start the stack again.
        </span>
      )}
      <span className="font-mono text-fg-muted">
        {(status.size_bytes / 1024 / 1024).toFixed(1)} MiB on disk{status.keep_days ? ` · kept ${status.keep_days} days` : ""}
      </span>
    </div>
  );
}

function Logs() {
  const [node, setNode] = useState(useSearchParams().get("node") ?? "");
  const [severity, setSeverity] = useState("");
  const [hours, setHours] = useState("24");
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [live, setLive] = useState(true);
  const [rows, setRows] = useState<Message[] | null>(null);
  const [older, setOlder] = useState<Message[]>([]);
  const [more, setMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hosts = useResource<{ id: string; name: string }[]>("/syslog/hosts");
  const reloadHosts = hosts.reload;
  const status = useResource<Status>("/syslog/status");

  useEffect(() => {
    const t = setTimeout(() => setQ(typed.trim()), 400);
    return () => clearTimeout(t);
  }, [typed]);

  // a host shows up in the list with its first message
  useEffect(() => {
    const t = setInterval(reloadHosts, HOSTS_MS);
    return () => clearInterval(t);
  }, [reloadHosts]);

  const params = new URLSearchParams({ hours, limit: String(PAGE) });
  if (node) params.set("node_id", node);
  if (severity) params.set("severity", severity);
  if (q) params.set("q", q);
  const query = params.toString();
  // the refresh stops while older pages are shown: the newest page must not move under them
  const polling = live && older.length === 0;

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      const r = await api<Message[]>(`/syslog?${query}`);
      if (cancelled) return;
      if (r.ok) {
        setRows(r.data);
        setMore(r.data.length === PAGE);
        setError(null);
      } else setError(message(r.code));
      if (polling) timer = setTimeout(() => void load(), POLL_MS);
    };
    void load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [query, polling]);

  /** Changing a filter starts again from the newest page. */
  const filter = (set: (v: string) => void) => (value: string) => {
    set(value);
    setOlder([]);
  };

  async function loadOlder() {
    const last = older.at(-1) ?? rows?.at(-1);
    if (!last) return;
    const p = new URLSearchParams(query);
    p.set("before", last.received_at);
    p.set("before_id", String(last.id));
    const r = await api<Message[]>(`/syslog?${p.toString()}`);
    if (!r.ok) return setError(message(r.code));
    setOlder((o) => [...o, ...r.data]);
    setMore(r.data.length === PAGE);
  }

  const shown = [...(rows ?? []), ...older];
  return (
    <Card title="Messages">
      <Receiver status={status.data} />
      <div className="mb-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-[2fr_1fr_1fr_1fr_auto] lg:items-end">
        <Field label="Search">
          <TextInput placeholder="Text or program" value={typed} onChange={(e) => filter(setTyped)(e.target.value)} />
        </Field>
        <Field label="Host">
          <Select value={node} onChange={(e) => filter(setNode)(e.target.value)}>
            <option value="">All hosts</option>
            {/* opened from a node page that has sent nothing: the filter must stay visible */}
            {node && hosts.data && !hosts.data.some((n) => n.id === node) && <option value={node}>Selected host (no messages)</option>}
            {(hosts.data ?? []).map((n) => (
              <option key={n.id} value={n.id}>
                {n.name}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Severity">
          <Select value={severity} onChange={(e) => filter(setSeverity)(e.target.value)}>
            <option value="">Any</option>
            {SEVERITIES.slice(0, 7).map((s, i) => (
              <option key={s} value={i}>
                {s} or worse
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Time">
          <Select value={hours} onChange={(e) => filter(setHours)(e.target.value)}>
            {RANGES.map(([h, label]) => (
              <option key={h} value={h}>
                {label}
              </option>
            ))}
          </Select>
        </Field>
        <Button
          variant={polling ? "primary" : "secondary"}
          aria-pressed={polling}
          onClick={() => {
            setOlder([]);
            setLive(!polling);
          }}
        >
          {polling ? "Live" : "Paused"}
        </Button>
      </div>
      {error && <Alert>{error}</Alert>}
      {rows === null && !error && <Loading />}
      {rows?.length === 0 && (
        <p className="text-sm text-fg-muted">
          No message. Point a device&apos;s syslog at this server, port 514 (UDP or TCP); the device must be in the inventory with the
          address it sends from.
        </p>
      )}
      {shown.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-left font-mono text-[11px]">
            <thead className="border-b border-line font-sans text-fg-muted">
              <tr>
                <th className="py-1 pr-3 font-medium">Received</th>
                <th className="py-1 pr-3 font-medium">Host</th>
                <th className="py-1 pr-3 font-medium">Severity</th>
                <th className="py-1 pr-3 font-medium">Program</th>
                <th className="w-full py-1 font-medium">Message</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {shown.map((m) => (
                <tr key={m.id} className="align-top hover:bg-elevated/50">
                  <td className="whitespace-nowrap py-1 pr-3 text-fg-muted">{new Date(m.received_at).toLocaleString()}</td>
                  <td className="whitespace-nowrap py-1 pr-3" title={m.source_ip}>
                    {m.node_name}
                  </td>
                  <td className={`py-1 pr-3 ${color(m.severity)}`}>{SEVERITIES[m.severity]}</td>
                  <td className="whitespace-nowrap py-1 pr-3 text-fg-secondary">{m.app}</td>
                  <td className="whitespace-pre-wrap break-all py-1">{m.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {more && shown.length > 0 && (
        <div className="mt-2 flex justify-center">
          <Button onClick={() => void loadOlder()}>Older messages</Button>
        </div>
      )}
    </Card>
  );
}

export default function LogsPage() {
  return (
    <RequirePermission permission="inventory.read">
      <div className="space-y-4">
        <h1 className="flex items-center gap-2 text-lg font-semibold">
          <ScrollText className="h-5 w-5 text-telemetry" aria-hidden /> Logs
        </h1>
        <Suspense fallback={<Loading />}>
          <Logs />
        </Suspense>
      </div>
    </RequirePermission>
  );
}
