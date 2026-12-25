"""/api/v1/homepage/summary: the figures shown by a gethomepage.dev `customapi` widget.

A dashboard cannot sign in (session cookie, maybe TOTP), so this one endpoint takes a static
bearer token, JANUS_HOMEPAGE_TOKEN. Unset (the default) the endpoint does not exist. The token
gives read access to these figures only, over the whole inventory: there is no user, so no scope.
"""

import hmac
from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import text

router = APIRouter(prefix="/homepage", tags=["monitoring"])

TOP = 5

CATEGORIES = (
    "host",
    "resources",
    "services",
    "network",
    "virtualization",
    "containers",
    "backup",
    "logs",
    "other",
)
_BY_KIND = {
    "host": "host",
    "metric": "resources",
    "forecast": "resources",
    "service": "services",
    "systemd": "services",
    "process": "services",
    "http": "network",
    "tcp": "network",
    "port": "network",
    "snmp": "network",
    "fritzbox": "network",
    "backup": "backup",
    "logs": "logs",
}
# kind "probe": the first part of the probe's name says what it reads
_BY_PROBE = {
    "proxmox": "virtualization",
    "docker": "containers",
    "docker_container": "containers",
    "docker_image": "containers",
    "postgres": "services",
    "httpd": "services",
    "service_tcp": "network",
    "service_http": "network",
    "snmp_traps": "logs",
}


def category(kind: str, probe: str | None) -> str:
    if kind == "probe":
        return _BY_PROBE.get((probe or "").split(".")[0], "other")
    return _BY_KIND.get(kind, "other")


# the worst first, and among equals the ones nobody has taken, newest first
OPEN_PROBLEMS = """
SELECT p.state, p.acknowledged_at, c.kind, c.params->>'probe' AS probe, c.name AS check_name,
       n.id AS node_id, n.name AS node_name,
       EXISTS (
         SELECT 1 FROM downtime d WHERE d.starts_at <= now() AND d.ends_at > now()
           AND (d.check_id = c.id OR d.node_id = c.node_id OR d.group_id IN
                (SELECT group_id FROM node_group_member m WHERE m.node_id = c.node_id))
       ) AS in_downtime
FROM problem p JOIN service_check c ON c.id = p.check_id JOIN node n ON n.id = c.node_id
WHERE p.closed_at IS NULL
ORDER BY CASE p.state WHEN 'crit' THEN 0 WHEN 'unknown' THEN 1 ELSE 2 END,
         p.acknowledged_at IS NOT NULL, p.opened_at DESC
"""

DOWN_HOSTS = """
SELECT count(DISTINCT c.node_id)
FROM service_check c JOIN check_state s ON s.check_id = c.id
WHERE c.kind = 'host' AND c.enabled AND s.hard_state = 'crit'
"""

AGENT_NODES = "SELECT node_id FROM agent WHERE enrolled_at IS NOT NULL AND revoked_at IS NULL"


def _authorize(request: Request) -> None:
    expected = request.app.state.settings.homepage_token
    if expected is None:
        raise HTTPException(404, "not_found")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode(), expected.get_secret_value().encode()
    ):
        raise HTTPException(401, "not_authenticated", {"WWW-Authenticate": "Bearer"})


@router.get("/summary")
async def summary(request: Request) -> dict[str, Any]:
    """Problems under a downtime are counted apart and left out of every other figure."""
    _authorize(request)
    async with request.app.state.engine.connect() as conn:
        total_hosts = int(await conn.scalar(text("SELECT count(*) FROM node")) or 0)
        down = int(await conn.scalar(text(DOWN_HOSTS)) or 0)
        agents = [str(r.node_id) for r in await conn.execute(text(AGENT_NODES))]
        rows = (await conn.execute(text(OPEN_PROBLEMS))).all()

    open_now = [r for r in rows if not r.in_downtime]
    states = Counter(r.state for r in open_now)
    categories = Counter(category(r.kind, r.probe) for r in open_now)
    affected = len({r.node_id for r in open_now})
    online = sum(1 for node_id in agents if request.app.state.agents.get(node_id))
    return {
        "hosts": {
            "total": total_hosts,
            "ok": total_hosts - affected,
            "with_problems": affected,
            "down": down,
        },
        "agents": {"total": len(agents), "online": online, "offline": len(agents) - online},
        "problems": {
            "total": len(open_now),
            "crit": states["crit"],
            "warn": states["warn"],
            "unknown": states["unknown"],
            "unacknowledged": sum(1 for r in open_now if r.acknowledged_at is None),
            "in_downtime": len(rows) - len(open_now),
        },
        "categories": {name: categories[name] for name in CATEGORIES},
        "top": [
            {"title": f"{r.node_name} · {r.check_name}", "state": r.state.upper()}
            for r in open_now[:TOP]
        ],
    }
