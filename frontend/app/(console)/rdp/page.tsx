"use client";

import { Maximize2, MonitorPlay, X } from "lucide-react";
import dynamic from "next/dynamic";
import { Suspense, useRef, useState } from "react";

import { Alert, Button, Card, Loading } from "@/components/ui";
import type { RdpHandle, RdpStatus } from "@/components/RdpView";
import { message, useResource } from "@/lib/api";
import { RequirePermission } from "@/lib/auth";
import type { InventoryNode } from "@/lib/inventory";

const RdpView = dynamic(() => import("@/components/RdpView").then((m) => m.RdpView), { ssr: false });

const ERRORS: Record<string, string> = {
  rdp_unavailable: "The RDP gateway (guacd) is not running. Turn on the `rdp` profile of the stack.",
  rdp_failed: "The remote desktop did not answer. Check the address, the port, the security mode and the credential.",
  no_rdp_capability: "This node has no RDP capability.",
  rdp_disabled: "The RDP capability of this node is disabled.",
  no_credential: "No credential is attached to the RDP capability.",
  vault_unavailable: "The vault is not available.",
  credential_unreadable: "The credential cannot be read.",
  forbidden: "You are not allowed to open remote desktops.",
};

function Session({ node, onClose }: { node: InventoryNode; onClose: () => void }) {
  const [status, setStatus] = useState<RdpStatus>({ state: "connecting" });
  const view = useRef<RdpHandle>(null);
  const pane = useRef<HTMLDivElement>(null);
  const line =
    status.state === "connected"
      ? "connected · recorded in the audit log"
      : status.state === "error"
        ? (ERRORS[status.code] ?? message(status.code))
        : status.state === "closed"
          ? "closed"
          : "connecting…";
  return (
    <Card>
      <div className="mb-2 flex items-center gap-2 text-xs">
        <span className="font-semibold">{node.name}</span>
        <span className="font-mono text-fg-muted">{node.address}</span>
        <span className="font-mono text-[10px] text-fg-muted">{line}</span>
        <div className="ml-auto flex gap-1">
          <Button onClick={() => view.current?.ctrlAltDel()} disabled={status.state !== "connected"}>
            Ctrl+Alt+Del
          </Button>
          <Button onClick={() => void pane.current?.requestFullscreen?.()} title="Full screen">
            <Maximize2 className="h-3 w-3" aria-hidden />
          </Button>
          <Button onClick={onClose}>
            <X className="h-3 w-3" aria-hidden /> Disconnect
          </Button>
        </div>
      </div>
      {(status.state === "error" || status.state === "closed") && (
        <div className="mb-2">
          <Alert>{line}</Alert>
        </div>
      )}
      <div ref={pane} className="h-[70vh] overflow-hidden rounded border border-line bg-black">
        <RdpView ref={view} nodeId={node.id} onStatus={setStatus} />
      </div>
    </Card>
  );
}

function Page() {
  const nodes = useResource<InventoryNode[]>("/nodes");
  const [open, setOpen] = useState<InventoryNode | null>(null);
  const targets = (nodes.data ?? []).filter((n) => n.capabilities.some((c) => c.kind === "rdp" && c.enabled));
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold">Remote desktop</h1>
        <p className="text-xs text-fg-muted">
          Windows, or Linux hosts that run xrdp. The address and the credential come from the inventory (RDP capability); every session is audited.
        </p>
      </div>
      {open && <Session key={open.id} node={open} onClose={() => setOpen(null)} />}
      {nodes.loading && <Loading />}
      {!nodes.loading && targets.length === 0 && (
        <Alert kind="info">No node has an RDP capability yet. Add one to a node in the Inventory (credential of kind “RDP user + password”).</Alert>
      )}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {targets.map((n) => (
          <Card key={n.id}>
            <div className="flex items-center gap-2">
              <MonitorPlay className="h-4 w-4 text-fg-muted" aria-hidden />
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold">{n.name}</div>
                <div className="font-mono text-[11px] text-fg-muted">{n.address}</div>
              </div>
              <Button className="ml-auto" variant="primary" onClick={() => setOpen(n)}>
                Connect
              </Button>
            </div>
          </Card>
        ))}
      </div>
    </div>
  );
}

export default function RdpPage() {
  return (
    <RequirePermission permission="rdp.connect">
      <Suspense fallback={<Loading />}>
        <Page />
      </Suspense>
    </RequirePermission>
  );
}
