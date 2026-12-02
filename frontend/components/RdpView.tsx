"use client";

import Guacamole from "guacamole-common-js";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";

export type RdpStatus =
  | { state: "connecting" }
  | { state: "connected" }
  | { state: "error"; code: string }
  | { state: "closed" };

export type RdpHandle = { ctrlAltDel: () => void; focus: () => void };

// Guacamole.Client states
const WAITING = 2;
const CONNECTED = 3;
const DISCONNECTED = 5;

/** A remote desktop through the RDP gateway (Guacamole protocol over a web socket). The target is
 *  chosen by the server from the inventory: only the node id and the screen size are sent. */
export const RdpView = forwardRef<RdpHandle, { nodeId: string; onStatus: (s: RdpStatus) => void }>(function RdpView(
  { nodeId, onStatus },
  handle,
) {
  const box = useRef<HTMLDivElement>(null);
  const screen = useRef<HTMLDivElement>(null);
  const statusRef = useRef(onStatus);
  const clientRef = useRef<{ sendKeyEvent: (down: number, key: number) => void } | null>(null);

  useEffect(() => {
    statusRef.current = onStatus;
  });

  useImperativeHandle(handle, () => ({
    ctrlAltDel: () => {
      const c = clientRef.current;
      if (!c) return;
      for (const key of [0xffe3, 0xffe9, 0xffff]) c.sendKeyEvent(1, key); // Ctrl, Alt, Delete
      for (const key of [0xffff, 0xffe9, 0xffe3]) c.sendKeyEvent(0, key);
    },
    focus: () => screen.current?.focus(),
  }));

  useEffect(() => {
    const host = box.current;
    const surface = screen.current;
    if (!host || !surface) return;
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const tunnel = new Guacamole.WebSocketTunnel(`${proto}://${window.location.host}/api/v1/rdp/ws`);
    const client = new Guacamole.Client(tunnel);
    clientRef.current = client;
    const display = client.getDisplay();
    const element: HTMLElement = display.getElement();
    surface.appendChild(element);

    let ended = false;
    client.onstatechange = (state: number) => {
      if (state === CONNECTED) statusRef.current({ state: "connected" });
      else if (state === DISCONNECTED && !ended) statusRef.current({ state: "closed" });
      else if (state === WAITING) statusRef.current({ state: "connecting" });
    };
    client.onerror = (status: { code: number; message?: string }) => {
      ended = true;
      // the gateway closes with a code the user can read (see the close reasons of the API)
      statusRef.current({ state: "error", code: status.message || `rdp_error_${status.code}` });
    };

    // fit the remote screen to the box: scale down, never up, and ask the server for the box size
    const fit = () => {
      const w = host.clientWidth;
      const h = host.clientHeight;
      const dw = display.getWidth();
      const dh = display.getHeight();
      if (dw > 0 && dh > 0) display.scale(Math.min(w / dw, h / dh));
    };
    display.onresize = fit;
    const observer = new ResizeObserver(() => {
      fit();
    });
    observer.observe(host);

    const mouse = new Guacamole.Mouse(element);
    const send = (state: unknown) => client.sendMouseState(state);
    mouse.onEach(["mousedown", "mouseup", "mousemove"], (e: { state: unknown }) => send(e.state));
    const keyboard = new Guacamole.Keyboard(surface);
    keyboard.onkeydown = (key: number) => client.sendKeyEvent(1, key);
    keyboard.onkeyup = (key: number) => client.sendKeyEvent(0, key);
    surface.focus();

    const width = Math.max(800, Math.round(host.clientWidth));
    const height = Math.max(600, Math.round(host.clientHeight));
    client.connect(new URLSearchParams({ node_id: nodeId, width: String(width), height: String(height), dpi: "96" }).toString());

    return () => {
      ended = true;
      observer.disconnect();
      keyboard.onkeydown = keyboard.onkeyup = null;
      client.disconnect();
      clientRef.current = null;
    };
  }, [nodeId]);

  return (
    <div ref={box} className="h-full w-full overflow-hidden bg-black">
      <div ref={screen} tabIndex={0} className="h-full w-full outline-none" />
    </div>
  );
});
