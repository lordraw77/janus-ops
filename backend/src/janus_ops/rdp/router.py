"""/api/v1/rdp: a remote desktop in the browser (Windows, or Linux with xrdp).

The browser speaks the Guacamole protocol (guacamole-common-js) over a web socket; this gateway
opens the RDP session through guacd, a sidecar that does the RDP work, with the address and the
credential taken from the inventory (the browser never chooses where to connect, and the password
never reaches it). Needs `rdp.connect`, the node in the user's scope and an enabled `rdp`
capability. Audited at start and end.
"""

import asyncio
import contextlib
import logging
import time
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query, WebSocket
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect

from janus_ops import audit
from janus_ops import scope as node_scope
from janus_ops.containers.router import _close, _ws_session
from janus_ops.crypto import DecryptionError
from janus_ops.rdp import guac
from janus_ops.vault import Vault, VaultUnavailable

log = logging.getLogger(__name__)
router = APIRouter(prefix="/rdp", tags=["rdp"])
CHUNK = 65536


def _target(row: Any, secret: dict[str, Any]) -> dict[str, str]:
    """The guacd parameters of one RDP connection. Only the inventory decides host and port."""
    config: dict[str, Any] = row.config or {}
    username = str(row.cred_user or "")
    domain = str(config.get("domain") or "")
    if "\\" in username and not domain:  # DOMAIN\user
        domain, username = username.split("\\", 1)
    return {
        "hostname": str(row.address),
        "port": str(int(config.get("port", 3389))),
        "username": username,
        "password": str(secret.get("secret", "")),
        "domain": domain,
        "security": str(config.get("security", "any")),
        "ignore-cert": "true" if config.get("ignore_cert", True) else "false",
        "resize-method": "display-update",
        "enable-wallpaper": "false",
        "enable-font-smoothing": "true",
        "disable-audio": "false",
        "clipboard-encoding": "UTF-8",
    }


async def _load(ws: WebSocket, node_id: uuid.UUID) -> tuple[Any, dict[str, Any]] | str:
    """The node's RDP capability with its decrypted credential, or the error code."""
    async with ws.app.state.engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT n.id, n.name, n.address, c.enabled, c.config, c.credential_id,"
                    " cr.username AS cred_user, cr.ciphertext, cr.nonce, cr.dek_wrapped"
                    " FROM node n JOIN node_capability c ON c.node_id = n.id AND c.kind = 'rdp'"
                    " LEFT JOIN credential cr ON cr.id = c.credential_id WHERE n.id = :id"
                ),
                {"id": node_id},
            )
        ).first()
    if row is None:
        return "no_rdp_capability"
    if not row.enabled:
        return "rdp_disabled"
    if row.credential_id is None:
        return "no_credential"
    vault: Vault = ws.app.state.vault
    try:
        secret = vault.reveal(str(row.credential_id), row.ciphertext, row.nonce, row.dek_wrapped)
    except VaultUnavailable:
        return "vault_unavailable"
    except DecryptionError:
        return "credential_unreadable"
    return row, secret


@router.websocket("/ws")
async def rdp_ws(
    ws: WebSocket,
    node_id: uuid.UUID,
    width: Annotated[int, Query(ge=200, le=4096)] = 1280,
    height: Annotated[int, Query(ge=200, le=4096)] = 720,
    dpi: Annotated[int, Query(ge=48, le=300)] = 96,
) -> None:
    """Guacamole tunnel: the first message is the internal "ready" instruction, then the
    instructions of the session in both directions."""
    await ws.accept(
        subprotocol="guacamole" if "guacamole" in ws.scope.get("subprotocols", []) else None
    )
    session = await _ws_session(ws, "rdp.connect")
    if session is None:
        return
    engine = ws.app.state.engine
    async with engine.connect() as conn:
        if not await node_scope.allows(conn, session, node_id):
            return await _close(ws, "not_found", 4404)
    loaded = await _load(ws, node_id)
    if isinstance(loaded, str):
        return await _close(ws, loaded, 4409)
    row, secret = loaded
    settings = ws.app.state.settings
    host, _, port = settings.guacd_addr.rpartition(":")
    try:
        stream_r, stream_w = await asyncio.wait_for(asyncio.open_connection(host, int(port)), 5)
    except (OSError, TimeoutError):
        return await _close(ws, "rdp_unavailable", 4502)  # guacd is not running
    reader = guac.Reader(stream_r)
    try:
        connection = await guac.handshake(
            reader, stream_w, "rdp", _target(row, secret), (width, height, dpi)
        )
    except (guac.GuacError, TimeoutError, OSError, ConnectionError) as exc:
        stream_w.close()
        code = exc.code if isinstance(exc, guac.GuacError) else "rdp_failed"
        detail = f"{code}:{exc.detail}" if isinstance(exc, guac.GuacError) and exc.detail else code
        log.warning("rdp handshake failed: node=%s %s", row.name, detail)
        return await _close(ws, "rdp_failed", 4502)
    del secret  # the password has left our hands

    ip = ws.client.host if ws.client else None

    async def audit_event(action: str, payload: dict[str, Any]) -> None:
        async with engine.begin() as db:
            await audit.append(
                db,
                action=action,
                actor_id=session.user_id,
                actor_name=session.username,
                source_ip=ip,
                target_type="node",
                target_id=row.name,
                payload=payload,
            )

    started = time.monotonic()
    await audit_event("rdp.started", {"address": row.address})
    await ws.send_text(guac.encode("", connection or str(uuid.uuid4())))  # tunnel is ready

    async def to_browser() -> str:
        while True:
            data = await reader.read()
            if data is None:
                return "ended"
            await ws.send_text(data)

    async def from_browser() -> str:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return "closed"
            data = msg.get("text")
            if data:
                stream_w.write(data.encode())
                await stream_w.drain()

    async def limit() -> str:
        await asyncio.sleep(settings.rdp_max_session_s)
        return "time_limit"

    tasks = [asyncio.create_task(c) for c in (to_browser(), from_browser(), limit())]
    reason = "error"
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        reason = next(iter(done)).result()
    except guac.GuacError:
        reason = "protocol_error"
    except Exception:
        log.exception("rdp session failed")
    finally:
        for t in tasks:
            t.cancel()
        with contextlib.suppress(Exception):
            stream_w.close()
        # shielded: the end of a session is recorded even if this task is being cancelled
        await asyncio.shield(
            audit_event(
                "rdp.ended", {"reason": reason, "duration_s": round(time.monotonic() - started)}
            )
        )
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await ws.close()
