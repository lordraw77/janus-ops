"use client";

import { useEffect, useRef } from "react";
import RFB from "@novnc/novnc";
import { api } from "@/lib/api";

export type VncStatus =
  | { state: "connecting" }
  | { state: "connected" }
  | { state: "error"; code: string }
  | { state: "closed"; reason: string };

/** A graphical console (noVNC). `ticketPath` is POSTed with `ticketBody` to get `{token, password}`;
 *  the RFB stream then goes through the web socket `wsPath?token=…` (a one-time token). */
export function VncView({
  ticketPath,
  ticketBody,
  wsPath,
  onStatus,
}: {
  ticketPath: string;
  ticketBody: unknown;
  wsPath: string;
  onStatus: (s: VncStatus) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const statusRef = useRef(onStatus);
  useEffect(() => {
    statusRef.current = onStatus;
  });
  const body = JSON.stringify(ticketBody);

  useEffect(() => {
    let rfb: RFB | null = null;
    let stopped = false;
    const el = box.current;
    if (!el) return;
    void (async () => {
      const r = await api<{ token: string; password: string }>(ticketPath, { method: "POST", body: JSON.parse(body) });
      if (stopped) return;
      if (!r.ok) return statusRef.current({ state: "error", code: r.code });
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const url = `${proto}://${window.location.host}/api/v1${wsPath}?token=${encodeURIComponent(r.data.token)}`;
      rfb = new RFB(el, url, { credentials: { password: r.data.password } });
      rfb.scaleViewport = true;
      rfb.resizeSession = false;
      rfb.addEventListener("connect", () => statusRef.current({ state: "connected" }));
      rfb.addEventListener("disconnect", (e: Event) => {
        const clean = (e as CustomEvent<{ clean: boolean }>).detail?.clean;
        statusRef.current(stopped ? { state: "closed", reason: "closed" } : clean ? { state: "closed", reason: "ended" } : { state: "error", code: "console_disconnected" });
      });
    })();
    return () => {
      stopped = true;
      rfb?.disconnect();
    };
  }, [ticketPath, wsPath, body]);

  return <div ref={box} className="h-full w-full" />;
}
