"""Docker probes: the state of a Compose stack on a node, from one `GET /containers/json`.

The node needs the `docker` capability (through its agent or SSH). The stack is the Compose
project name (label `com.docker.compose.project`); the call and the labels are fixed here.
"""

import contextlib
import json
import re
from typing import Any

from janus_ops.containers import docker
from janus_ops.containers.docker import DockerError
from janus_ops.monitoring.probes.base import Ctx, Probe, ProbeError, SnapshotCache, Target, fmt

CACHE = SnapshotCache()
PROJECT = "com.docker.compose.project"
ACTOR = ("system", "monitoring")


def _fail(exc: DockerError) -> ProbeError:
    if exc.code == "no_docker_capability":
        return ProbeError("no_capability")
    if exc.code in ("agent_offline", "ssh_unreachable", "docker_unavailable"):
        return ProbeError("unreachable", exc.code)
    return ProbeError("docker_error", exc.code)


async def _opener(ctx: Ctx, target: Target) -> Any:
    if ctx.docker is None:
        raise ProbeError("docker_unavailable")
    try:
        host = await ctx.docker.host(target.node_id)
        return await ctx.docker.opener(host, ACTOR)
    except DockerError as exc:
        raise _fail(exc) from None


async def _snapshot(ctx: Ctx, target: Target) -> dict[str, Any]:
    opener = await _opener(ctx, target)
    try:
        rows = await docker.call(opener, "GET", "/containers/json", {"all": True})
    except DockerError as exc:
        raise _fail(exc) from None
    stacks: dict[str, list[dict[str, str]]] = {}
    for c in rows or []:
        project = (c.get("Labels") or {}).get(PROJECT)
        if project:
            names = c.get("Names") or ["?"]
            stacks.setdefault(project, []).append(
                {
                    "name": str(names[0]).lstrip("/"),
                    "state": str(c.get("State") or ""),
                    "status": str(c.get("Status") or ""),
                }
            )
    return {"stacks": stacks}


async def snapshot(ctx: Ctx, target: Target) -> dict[str, Any]:
    return await CACHE.get(f"docker:{target.node_id}", lambda: _snapshot(ctx, target))


# ---------------------------------------------------------------- one container

CONTAINER_CACHE = SnapshotCache()
CONTAINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


async def _container_snapshot(ctx: Ctx, target: Target) -> dict[str, Any]:
    name = str(target.args["container"])
    if not CONTAINER.fullmatch(name):
        raise ProbeError("bad_response", "invalid container name")
    opener = await _opener(ctx, target)
    try:
        info = await docker.call(opener, "GET", docker.path("containers", name, "json"))
    except DockerError as exc:
        if exc.code == "not_found" or exc.status == 404:
            raise ProbeError("no_such_container", name) from None
        raise _fail(exc) from None
    state = info.get("State") or {}
    snap: dict[str, Any] = {
        "name": name,
        "running": bool(state.get("Running")),
        "status": str(state.get("Status") or ""),
        "health": str((state.get("Health") or {}).get("Status") or ""),
        "restarts": float(info.get("RestartCount") or 0),
        "mem_pct": None,
    }
    if snap["running"]:
        # one sample (precpu is filled): the same numbers `docker stats` shows
        with contextlib.suppress(DockerError):
            stats = await docker.call(
                opener,
                "GET",
                docker.path("containers", name, "stats"),
                {"stream": "false", "one-shot": "false"},
            )
            snap["mem_pct"] = docker.compute_stats(stats).get("mem_pct")
    return snap


async def container_snapshot(ctx: Ctx, target: Target) -> dict[str, Any]:
    key = f"docker-c:{target.node_id}:{target.args.get('container')}"
    return await CONTAINER_CACHE.get(key, lambda: _container_snapshot(ctx, target))


def _c_running(s: dict[str, Any], _: dict[str, Any]) -> tuple[float, str]:
    return float(s["running"]), f"container {s['name']} is {s['status'] or 'unknown'}"


def _c_healthy(s: dict[str, Any], _: dict[str, Any]) -> tuple[float, str]:
    if not s["health"]:
        return 1.0, f"container {s['name']} has no healthcheck"
    return float(s["health"] == "healthy"), f"container {s['name']} health is {s['health']}"


def _c_restarts(s: dict[str, Any], _: dict[str, Any]) -> tuple[float, str]:
    return s["restarts"], f"container {s['name']} restarted {fmt(s['restarts'])} times"


def _c_mem(s: dict[str, Any], _: dict[str, Any]) -> tuple[float, str]:
    if s["mem_pct"] is None:
        if not s["running"]:
            return 0.0, f"container {s['name']} is {s['status'] or 'not running'}"
        raise ProbeError("bad_response", "no memory sample")
    return float(s["mem_pct"]), f"container {s['name']} uses {s['mem_pct']:.1f}% of its memory"


def _cp(name: str, unit: str, description: str, extract: Any) -> Probe:
    return Probe(
        f"docker_container.{name}",
        "docker_container",
        unit,
        description,
        "docker",
        {"container": True},
        extract,
    )


CONTAINER_PROBES = [
    _cp("running", "", "1 when the container is running, 0 when not", _c_running),
    _cp("healthy", "", "1 when its healthcheck passes (or it has none), 0 when not", _c_healthy),
    _cp("restarts", "", "Times the engine restarted the container (a restart loop)", _c_restarts),
    _cp("mem_pct", "%", "Memory use against the container's limit", _c_mem),
]

# ---------------------------------------------------------------- newer images of a stack

# the registry is asked at most once an hour per stack: public registries limit anonymous pulls
IMAGE_CACHE = SnapshotCache(ttl_s=3600.0)


async def _image_snapshot(ctx: Ctx, target: Target) -> dict[str, Any]:
    stack = str(target.args["stack"])
    opener = await _opener(ctx, target)
    try:
        rows = await docker.call(
            opener,
            "GET",
            "/containers/json",
            {"all": True, "filters": json.dumps({"label": [f"{PROJECT}={stack}"]})},
        )
    except DockerError as exc:
        raise _fail(exc) from None
    if not rows:
        raise ProbeError("no_such_stack", stack)
    outdated: list[str] = []
    unknown = 0
    for c in rows[:30]:
        name = str((c.get("Names") or ["?"])[0]).lstrip("/")
        try:
            if await docker.check_image(opener, c["Id"]) == "update_available":
                outdated.append(name)
        except DockerError:
            unknown += 1  # a local image, or a registry that does not answer
    return {"stack": stack, "outdated": outdated, "unknown": unknown, "total": len(rows)}


async def image_snapshot(ctx: Ctx, target: Target) -> dict[str, Any]:
    return await IMAGE_CACHE.get(
        f"docker-i:{target.node_id}:{target.args.get('stack')}",
        lambda: _image_snapshot(ctx, target),
    )


def _outdated(s: dict[str, Any], _: dict[str, Any]) -> tuple[float, str]:
    n = len(s["outdated"])
    if not n:
        return 0.0, f"stack {s['stack']}: images are up to date ({s['unknown']} not comparable)"
    return float(n), f"stack {s['stack']}: newer image for {', '.join(s['outdated'][:5])}"


IMAGE_PROBES = [
    Probe(
        "docker_image.stack_outdated",
        "docker_image",
        "",
        "Containers of the stack whose registry has a newer image (asked once an hour)",
        "docker",
        {"stack": True},
        _outdated,
    )
]


def _stack(s: dict[str, Any], args: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    name = str(args["stack"])
    rows = s["stacks"].get(name)
    if not rows:
        raise ProbeError("no_such_stack", name)
    return name, rows


def _not_running(s: dict[str, Any], args: dict[str, Any]) -> tuple[float, str]:
    name, rows = _stack(s, args)
    down = [c["name"] for c in rows if c["state"] != "running"]
    if not down:
        return 0.0, f"stack {name}: all {len(rows)} containers running"
    listed = ", ".join(down[:5]) + ("…" if len(down) > 5 else "")
    return float(len(down)), f"stack {name}: {fmt(len(down))} of {len(rows)} not running ({listed})"


def _unhealthy(s: dict[str, Any], args: dict[str, Any]) -> tuple[float, str]:
    name, rows = _stack(s, args)
    bad = [c["name"] for c in rows if "(unhealthy)" in c["status"]]
    if not bad:
        return 0.0, f"stack {name}: no unhealthy containers"
    return float(len(bad)), f"stack {name}: unhealthy {', '.join(bad[:5])}"


def _running(s: dict[str, Any], args: dict[str, Any]) -> tuple[float, str]:
    name, rows = _stack(s, args)
    n = sum(c["state"] == "running" for c in rows)
    return float(n), f"stack {name}: {n} of {len(rows)} containers running"


def _p(name: str, unit: str, description: str, extract: Any) -> Probe:
    return Probe(f"docker.{name}", "docker", unit, description, "docker", {"stack": True}, extract)


PROBES = [
    _p("stack_not_running", "", "Containers of the stack that are not running", _not_running),
    _p("stack_unhealthy", "", "Containers of the stack whose healthcheck fails", _unhealthy),
    _p("stack_running", "", "Containers of the stack that are running", _running),
]
