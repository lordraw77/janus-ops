"""/api/v1/syslog: the messages received from the nodes.

Needs `inventory.read`; a user sees the messages of the nodes in their scope. The search is
always bounded in time (`hours`), which is what keeps it usable without a text index.
Changing how long the messages are kept needs `archive.manage`, as for the other retentions.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from janus_ops import heartbeat
from janus_ops import scope as node_scope
from janus_ops.admin.common import record
from janus_ops.auth.deps import require_permission
from janus_ops.auth.sessions import Session
from janus_ops.monitoring import syslog

router = APIRouter(prefix="/syslog", tags=["monitoring"])
Reader = Annotated[Session, Depends(require_permission("inventory.read"))]
Manager = Annotated[Session, Depends(require_permission("archive.manage"))]


class SettingsIn(BaseModel):
    keep_days: int = Field(ge=1, le=3650)


@router.get("/status")
async def status(request: Request, _: Reader) -> dict[str, Any]:
    async with request.app.state.engine.connect() as conn:
        beat = await heartbeat.read(conn, syslog.HEARTBEAT)
        size = await conn.scalar(text("SELECT hypertable_size('syslog_message')"))
        chosen = await conn.scalar(text("SELECT keep_days FROM syslog_settings"))
    info = beat[1] if beat else {}
    # the receiver says what its environment holds: this process may not have the same
    default = info.get("default_keep_days") or request.app.state.settings.syslog_keep_days
    return {
        "enabled": beat is not None,
        "dropped": int(info.get("dropped", 0)),
        "received": int(info.get("received", 0)),
        "keep_days": chosen or default,
        "size_bytes": int(size or 0),
    }


@router.put("/settings", status_code=204)
async def put_settings(body: SettingsIn, request: Request, session: Manager) -> None:
    async with request.app.state.engine.begin() as conn:
        await conn.execute(
            text("UPDATE syslog_settings SET keep_days = :d, updated_by = :by, updated_at = now()"),
            {"d": body.keep_days, "by": session.username},
        )
    await record(
        request,
        session,
        "syslog.retention_changed",
        "retention",
        "syslog",
        {"keep_days": body.keep_days},
    )


@router.get("/hosts")
async def hosts(request: Request, session: Reader) -> list[dict[str, str]]:
    """The nodes in the user's scope that have at least one message kept."""
    scope_sql, params = session.scope.sql("n")
    sql = (
        "SELECT n.id, n.name FROM node n WHERE <SCOPE>"
        " AND EXISTS (SELECT 1 FROM syslog_message m WHERE m.node_id = n.id) ORDER BY n.name"
    )
    async with request.app.state.engine.connect() as conn:
        rows = await conn.execute(text(node_scope.fill(sql, scope_sql)), params)
        return [{"id": str(r.id), "name": r.name} for r in rows]


def _like(q: str) -> str:
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("")
async def list_messages(
    request: Request,
    session: Reader,
    node_id: uuid.UUID | None = None,
    severity: Annotated[int | None, Query(ge=0, le=7, description="this or worse")] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    hours: Annotated[int, Query(ge=1, le=24 * 3650)] = 24,
    before: datetime | None = None,
    before_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[dict[str, Any]]:
    """Newest first. `before` and `before_id` (of the last row shown) give the next page."""
    scope_sql, params = session.scope.sql("n")
    where = ["<SCOPE>", "m.received_at > now() - make_interval(hours => :hours)"]
    params.update(hours=hours, limit=limit)
    if node_id:
        where.append("m.node_id = :node")
        params["node"] = node_id
    if severity is not None:
        where.append("m.severity <= :severity")
        params["severity"] = severity
    if q and q.strip():
        where.append("(m.message ILIKE :q OR m.app ILIKE :q)")
        params["q"] = _like(q.strip())
    if before and before_id is not None:
        where.append("(m.received_at, m.id) < (:before, :before_id)")
        params.update(before=before, before_id=before_id)
    sql = (
        "SELECT m.id, m.received_at, m.node_id, n.name AS node_name, m.source_ip,"  # noqa: S608
        " m.facility, m.severity, m.app, m.message FROM syslog_message m"
        " JOIN node n ON n.id = m.node_id WHERE "
        + " AND ".join(where)
        + " ORDER BY m.received_at DESC, m.id DESC LIMIT :limit"
    )
    async with request.app.state.engine.connect() as conn:
        rows = await conn.execute(text(node_scope.fill(sql, scope_sql)), params)
        return [{**r._mapping, "node_id": str(r.node_id)} for r in rows]
