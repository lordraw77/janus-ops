"""/api/v1/proxmox: clusters, nodes, storage, guests (VM/LXC), snapshots, clone, migration,
tasks, backup audit and the xterm.js console (F5, FR-50..53).

`key` in the paths is the inventory node id of one Proxmox endpoint; requests fail over to the
other members of its cluster. Every change is audited; reads need inventory.read.
"""

import asyncio
import contextlib
import json
import logging
import re
import secrets
import ssl
import time
import uuid
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlencode

import asyncssh
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, WebSocket
from pydantic import BaseModel, Field
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

from janus_ops import audit
from janus_ops import scope as node_scope
from janus_ops.admin.common import record
from janus_ops.auth.deps import require_node_permission
from janus_ops.auth.sessions import Session
from janus_ops.containers.router import _close, _ws_session
from janus_ops.proxmox import ci_profile, deploy, profiles_router
from janus_ops.proxmox.access import Cluster, ProxmoxAccess
from janus_ops.proxmox.backup_audit import collect as backup_collect
from janus_ops.proxmox.ci_profile import Family
from janus_ops.proxmox.client import PveError, ssl_context
from janus_ops.terminal.connector import ConnectError, open_connection

log = logging.getLogger(__name__)
router = APIRouter(prefix="/proxmox", tags=["proxmox"])
router.include_router(profiles_router.router)
Reader = Annotated[Session, Depends(require_node_permission("inventory.read", "key"))]
Manager = Annotated[Session, Depends(require_node_permission("proxmox.manage", "key"))]
Console = Annotated[Session, Depends(require_node_permission("proxmox.console", "key"))]

GuestType = Literal["qemu", "lxc"]
PowerAction = Literal["start", "shutdown", "reboot", "stop", "suspend", "resume"]
PVE_NODE = r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$"
SNAPSHOT = r"^[A-Za-z][A-Za-z0-9_-]{1,39}$"
UPID = re.compile(r"^UPID:[A-Za-z0-9-]{1,63}:[0-9A-Fa-f:]+:[A-Za-z0-9_-]+:[^/\s]*:[^/\s]+:$")
HIDDEN_CONFIG = {"cipassword"}  # PVE masks it already; never pass it on
CONSOLE_IDLE_S = 1800
VNC_TICKET_TTL_S = 20  # PVE's vncproxy port waits only a few seconds for the first connection
STATUS = {
    "no_proxmox_capability": 404,
    "no_credential": 409,
    "pve_auth_failed": 502,
    "pve_forbidden": 403,
    "invalid_upid": 422,
    "vmid_in_use": 409,
    "image_not_found": 422,
    "storage_not_usable": 422,
    "node_not_online": 409,
    "profile_not_found": 404,
    "no_ssh_for_node": 502,
    "snippet_write_failed": 502,
}
NodeName = Annotated[str, Field(pattern=PVE_NODE)]


def _access(request: Request | WebSocket) -> ProxmoxAccess:
    access: ProxmoxAccess = request.app.state.proxmox
    return access


def _http(exc: PveError) -> HTTPException:
    status = STATUS.get(exc.code, 400 if exc.code == "pve_error" and exc.status < 500 else 502)
    return HTTPException(status, exc.code if not exc.detail else f"{exc.code}:{exc.detail}")


async def _call(
    request: Request,
    key: uuid.UUID,
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
) -> Any:
    try:
        return await _access(request).call(str(key), method, path, params, data)
    except PveError as exc:
        raise _http(exc) from None


async def _cluster(request: Request, key: uuid.UUID) -> Cluster:
    try:
        return await _access(request).cluster(str(key))
    except PveError as exc:
        raise _http(exc) from None


def _node(name: str) -> str:
    if not re.match(PVE_NODE, name):
        raise HTTPException(422, "invalid_node")
    return name


def _guest_path(node: str, kind: str, vmid: int, *rest: str) -> str:
    return "/" + "/".join(
        ["nodes", _node(node), kind, str(vmid), *(quote(r, safe="") for r in rest)]
    )


async def _audit(
    request: Request, session: Session, action: str, cluster: Cluster, target: str, payload: Any
) -> None:
    await record(
        request, session, f"proxmox.{action}", "proxmox", f"{cluster.name}/{target}", payload
    )


# ---------------------------------------------------------------- clusters and overview


@router.get("/clusters")
async def clusters(
    request: Request, session: Reader, refresh: bool = False
) -> list[dict[str, Any]]:
    """Clusters with at least one host in the user's scope; `key` is one of those hosts."""
    async with request.app.state.engine.connect() as conn:
        visible = await node_scope.visible_ids(conn, session)
    out = []
    for c in await _access(request).clusters(refresh):
        eps = [e for e in c.endpoints if visible is None or e.node_id in visible]
        if not eps:
            continue
        out.append(
            {
                "key": eps[0].node_id,
                "name": c.name,
                "standalone": c.standalone,
                "quorate": c.quorate,
                "error": c.error,
                "endpoints": [
                    {"node_id": e.node_id, "node_name": e.node_name, "address": e.address}
                    for e in eps
                ],
            }
        )
    return out


def _guest(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "vmid": r.get("vmid"),
        "name": r.get("name"),
        "type": r.get("type"),
        "node": r.get("node"),
        "status": r.get("status"),
        "template": bool(r.get("template")),
        "cpu": r.get("cpu"),
        "maxcpu": r.get("maxcpu"),
        "mem": r.get("mem"),
        "maxmem": r.get("maxmem"),
        "disk": r.get("disk"),
        "maxdisk": r.get("maxdisk"),
        "netin": r.get("netin"),
        "netout": r.get("netout"),
        "uptime": r.get("uptime"),
        "tags": [t for t in re.split(r"[;, ]", r.get("tags") or "") if t],
        "pool": r.get("pool"),
        "hastate": r.get("hastate"),
        "lock": r.get("lock"),
    }


@router.get("/{key}/overview")
async def overview(request: Request, key: uuid.UUID, _: Reader) -> dict[str, Any]:
    cluster = await _cluster(request, key)
    status, resources, version = await asyncio.gather(
        _call(request, key, "GET", "/cluster/status"),
        _call(request, key, "GET", "/cluster/resources"),
        _call(request, key, "GET", "/version"),
    )
    info: dict[str, Any] = next((s for s in status if s.get("type") == "cluster"), {})
    members = {s["name"]: s for s in status if s.get("type") == "node"}
    by_label = {e.label: e for e in cluster.endpoints}
    nodes = []
    for r in resources:
        if r.get("type") != "node":
            continue
        m = members.get(r["node"], {})
        ep = by_label.get(r["node"]) or next(
            (e for e in cluster.endpoints if e.address == m.get("ip")), None
        )
        nodes.append(
            {
                "node": r["node"],
                "status": r.get("status"),
                "ip": m.get("ip"),
                "local": bool(m.get("local")),
                "cpu": r.get("cpu"),
                "maxcpu": r.get("maxcpu"),
                "mem": r.get("mem"),
                "maxmem": r.get("maxmem"),
                "disk": r.get("disk"),
                "maxdisk": r.get("maxdisk"),
                "uptime": r.get("uptime"),
                "inventory_id": ep.node_id if ep else None,
            }
        )
    storage = [
        {
            "storage": r.get("storage"),
            "node": r.get("node"),
            "status": r.get("status"),
            "type": r.get("plugintype"),
            "shared": bool(r.get("shared")),
            "content": sorted((r.get("content") or "").split(",")) if r.get("content") else [],
            "disk": r.get("disk"),
            "maxdisk": r.get("maxdisk"),
        }
        for r in resources
        if r.get("type") == "storage"
    ]
    guests = [_guest(r) for r in resources if r.get("type") in ("qemu", "lxc")]
    online = sum(1 for n in nodes if n["status"] == "online")
    return {
        "cluster": {
            "name": cluster.name,
            "standalone": cluster.standalone,
            "quorate": bool(info.get("quorate")) if info else True,
            "nodes_online": online,
            "nodes_total": len(nodes),
            "version": version.get("version") if isinstance(version, dict) else None,
        },
        "nodes": sorted(nodes, key=lambda n: n["node"]),
        "storage": sorted(storage, key=lambda s: (s["storage"], s["node"])),
        "guests": sorted(guests, key=lambda g: int(g["vmid"] or 0)),
    }


@router.get("/{key}/nextid")
async def nextid(
    request: Request,
    key: uuid.UUID,
    _: Reader,
    vmid: Annotated[int | None, Query(ge=100, le=999_999_999)] = None,
) -> dict[str, Any]:
    """The next free id; with `vmid`, whether that id is free."""
    if vmid is None:
        return {"vmid": int(await _call(request, key, "GET", "/cluster/nextid"))}
    return {"vmid": vmid, "free": await _vmid_free(request, key, vmid)}


async def _vmid_free(request: Request, key: uuid.UUID, vmid: int) -> bool:
    try:
        await _access(request).call(str(key), "GET", "/cluster/nextid", {"vmid": vmid})
    except PveError as exc:  # PVE answers 400 "already exists" for an id in use
        if exc.code == "pve_error" and exc.status == 400:
            return False
        raise _http(exc) from None
    return True


# ---------------------------------------------------------------- deploy a cloud-init VM


async def _storage_configs(request: Request, key: uuid.UUID) -> dict[str, dict[str, Any]]:
    try:  # needs Datastore.Audit; without it directory paths are unknown, volume ids still work
        rows = await _access(request).call(str(key), "GET", "/storage")
    except PveError as exc:
        if exc.code != "pve_forbidden":
            raise _http(exc) from None
        return {}
    return {r["storage"]: r for r in rows if r.get("storage")}


async def _images(
    request: Request, key: uuid.UUID, node: str, resources: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], bool]:
    """Cloud images on the storages of `node`, restricted to JANUS_PVE_IMAGES_PATH if it matches
    any storage (otherwise everything is listed and the flag says the path matched nothing)."""
    configured = request.app.state.settings.pve_images_path
    stores = deploy.image_storages(resources, await _storage_configs(request, key), node)
    matching = [s for s in stores if deploy.path_allows(configured, s)]
    matched = bool(matching) or not configured
    images: list[dict[str, Any]] = []
    for store in matching if matching else stores:
        path = f"/nodes/{_node(node)}/storage/{quote(store['storage'], safe='')}/content"
        try:
            items = await _call(request, key, "GET", path, params={"content": store["content"]})
        except HTTPException:
            continue  # one unreadable storage must not hide the others
        images += [e for i in items if (e := deploy.image_entry(store, i))]
    return sorted(images, key=lambda i: (i["name"].lower(), i["storage"])), matched


@router.get("/{key}/deploy/{node}")
async def deploy_options(request: Request, key: uuid.UUID, node: str, _: Reader) -> dict[str, Any]:
    """What the deploy form offers for one PVE node: disk storages (Ceph first), bridges, images."""
    _node(node)
    resources = await _call(request, key, "GET", "/cluster/resources")
    try:
        nets = await _call(
            request, key, "GET", f"/nodes/{node}/network", params={"type": "any_bridge"}
        )
    except HTTPException:
        nets = []
    images, matched = await _images(request, key, node, resources)
    configs = await _storage_configs(request, key)
    return {
        "storages": deploy.disk_storages(resources, node),
        "bridges": sorted(
            ({"iface": n["iface"], "cidr": n.get("cidr")} for n in nets if n.get("iface")),
            key=lambda b: b["iface"],
        ),
        "images": images,
        "snippets": [
            {"storage": x["storage"], "shared": x["shared"]}
            for x in deploy.snippet_storages(resources, configs, node)
        ],
        "images_path": request.app.state.settings.pve_images_path,
        "images_path_matched": matched,
    }


HOSTNAME = r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
DEPLOY_WAIT_S = 300


class DeployIn(BaseModel):
    node: NodeName
    vmid: int = Field(ge=100, le=999_999_999)
    name: str = Field(pattern=HOSTNAME)
    ram: str = Field(max_length=20, description='"1gb", "16 GB", "512mb": converted to MiB')
    disk: str = Field(max_length=20, description='"32", "32G", "1T": GiB, rounded up')
    cores: int = Field(default=2, ge=1, le=256)
    storage: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    bridge: str = Field(default="vmbr0", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$")
    image: str = Field(max_length=500, description="`source` of an entry of the images list")
    ip: str = Field(default="dhcp", max_length=50)
    gateway: str | None = Field(default=None, max_length=45)
    dns: str | None = Field(default=None, max_length=200)
    ci_user: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    ci_password: str | None = Field(default=None, max_length=128, repr=False)
    ssh_keys: str | None = Field(default=None, max_length=8000)
    start: bool = True
    # cloud-init profile (see ci_profile): which one, which blocks are switched on or off for
    # this VM, the OS family it renders for (default: the profile's) and where the file goes
    ci_profile: uuid.UUID | None = None
    ci_blocks: dict[str, bool] = Field(default_factory=dict)
    ci_family: Family | None = None
    snippets_storage: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


async def _vendor_data(
    request: Request, body: DeployIn
) -> tuple[str, str, list[str], list[str]] | None:
    """(YAML, profile name, blocks on, DNS servers if that block is on) for the VM, or None when the
    profile adds nothing."""
    if body.ci_profile is None:
        return None
    async with request.app.state.engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT name, family, blocks FROM pve_ci_profile WHERE id = :id"),
                {"id": body.ci_profile},
            )
        ).first()
    if row is None:
        raise HTTPException(404, "profile_not_found")
    try:
        blocks = ci_profile.with_switches(
            ci_profile.Blocks.model_validate(row.blocks), body.ci_blocks
        )
        text_yaml = ci_profile.render(blocks, body.ci_family or row.family, body.ci_user)
    except ci_profile.ProfileError as exc:
        raise HTTPException(422, exc.code) from None
    dns = blocks.dns.servers if blocks.dns.enabled else []
    return (text_yaml, row.name, blocks.enabled(), dns) if text_yaml else None


async def _snippet_file(
    request: Request,
    session: Session,
    cluster: Cluster,
    node: str,
    store: dict[str, Any],
    filename: str,
    content: str | None,
) -> None:
    """Write (or, with content None, remove) a snippet in the storage's directory on the node.

    The PVE API cannot upload snippets, so this goes over SFTP with the node's SSH capability:
    first the node itself, then the other members when the storage is shared. The file is
    written under a temporary name and renamed, so a half-written file is never read."""
    members = sorted(cluster.endpoints, key=lambda e: e.label != node)
    members = [e for e in members if store["shared"] or e.label == node]
    folder, last = f"{store['base']}/snippets", "no_ssh_for_node"
    state = request.app.state
    for ep in members:
        try:
            opened = await open_connection(
                state.engine,
                state.vault,
                state.settings,
                ep.node_id,
                (session.user_id, session.username),
            )
        except ConnectError as exc:
            last = exc.code
            continue
        try:
            async with opened.conn.start_sftp_client() as sftp:
                if content is None:
                    with contextlib.suppress(asyncssh.SFTPNoSuchFile):
                        await sftp.remove(f"{folder}/{filename}")
                    return
                temp = f"{folder}/.{filename}.{uuid.uuid4().hex[:8]}"
                await sftp.makedirs(folder, exist_ok=True)
                async with sftp.open(temp, "wb") as remote:
                    await remote.write(content.encode())
                await sftp.chmod(temp, 0o644)
                await sftp.posix_rename(temp, f"{folder}/{filename}")
                return
        except (asyncssh.Error, OSError):
            last = "snippet_write_failed"
        finally:
            opened.close()
    raise HTTPException(STATUS.get(last, 502), last)


async def _wait_task(request: Request, key: uuid.UUID, node: str, upid: str) -> str:
    """Exit status of a task ("OK" when it went well), or "timeout"."""
    path = f"/nodes/{_node(node)}/tasks/{quote(upid, safe='')}/status"
    deadline = time.monotonic() + DEPLOY_WAIT_S
    while True:
        status = await _call(request, key, "GET", path)
        if status.get("status") == "stopped":
            return str(status.get("exitstatus") or "")
        if time.monotonic() > deadline:
            return "timeout"
        await asyncio.sleep(2)


@router.post("/{key}/deploy")
async def deploy_vm(
    request: Request, key: uuid.UUID, body: DeployIn, session: Manager
) -> dict[str, Any]:
    """Create a VM from a cloud image: create (imports the image), grow the disk to the size
    asked, optionally start. Everything is checked before the first change; after that each
    step is reported and the sequence stops at the first one that fails."""
    cluster = await _cluster(request, key)
    try:
        ram, size_gb = deploy.ram_mb(body.ram), deploy.disk_gb(body.disk)
        ci = deploy.cloudinit(
            body.ci_user, body.ci_password, body.ssh_keys, body.ip, body.gateway, body.dns
        )
    except deploy.DeployError as exc:
        raise HTTPException(422, exc.code) from None
    resources = await _call(request, key, "GET", "/cluster/resources")
    node = next(
        (r for r in resources if r.get("type") == "node" and r.get("node") == body.node), None
    )
    if not node or node.get("status") != "online":
        raise HTTPException(409, "node_not_online")
    if not any(s["storage"] == body.storage for s in deploy.disk_storages(resources, body.node)):
        raise HTTPException(422, "storage_not_usable")
    images, _ = await _images(request, key, body.node, resources)
    if not any(i["source"] == body.image for i in images):  # never pass a free-form path on
        raise HTTPException(422, "image_not_found")
    if not await _vmid_free(request, key, body.vmid):
        raise HTTPException(409, "vmid_in_use")
    vendor = await _vendor_data(request, body)
    store = None
    if vendor:
        configs = await _storage_configs(request, key)
        store = next(
            (
                x
                for x in deploy.snippet_storages(resources, configs, body.node)
                if x["storage"] == body.snippets_storage
            ),
            None,
        )
        if store is None:
            raise HTTPException(422, "snippets_storage_required")
    snippet_name = f"janus-{body.vmid}-vendor.yaml"

    config: dict[str, Any] = {
        "vmid": body.vmid,
        "name": body.name,
        "memory": ram,
        "cores": body.cores,
        "cpu": "x86-64-v2-AES",
        "ostype": "l26",
        "scsihw": "virtio-scsi-single",
        "scsi0": f"{body.storage}:0,import-from={body.image},discard=on",
        "ide2": f"{body.storage}:cloudinit",
        "net0": f"virtio,bridge={body.bridge}",
        "boot": "order=scsi0",
        "serial0": "socket",  # cloud images log to the serial console; also lets the console work
        "agent": "enabled=1",
        **ci,
    }
    if vendor and vendor[3] and "nameserver" not in config:
        # DNS also as the native field: cloud-init applies it with the network, before the first
        # package upgrade, which the block's own commands (run later) cannot do
        config["nameserver"] = " ".join(vendor[3])
    if vendor and store:
        config["cicustom"] = f"vendor={store['storage']}:snippets/{snippet_name}"
    steps: list[dict[str, Any]] = []
    result: dict[str, Any] = {"vmid": body.vmid, "node": body.node, "ok": False, "steps": steps}
    audit_payload = {
        **body.model_dump(mode="json", exclude={"ci_password", "ssh_keys"}),
        "ci_profile_name": vendor[1] if vendor else None,
        "ci_blocks_on": vendor[2] if vendor else [],
        "ram_mb": ram,
        "disk_gb": size_gb,
        "password_set": bool(body.ci_password),
        "ssh_keys": len((body.ssh_keys or "").splitlines()),
    }

    def step(name: str, ok: bool, detail: str = "") -> bool:
        steps.append({"step": name, "ok": ok, "detail": detail})
        return ok

    base = f"/nodes/{body.node}/qemu"
    if vendor and store:  # before the VM exists: a file that cannot be written stops here
        await _snippet_file(request, session, cluster, body.node, store, snippet_name, vendor[0])
        step("cloud-init file", True, f"{store['storage']}:snippets/{snippet_name}")
    try:
        upid = await _call(request, key, "POST", base, data=config)
    except HTTPException:
        if vendor and store:
            with contextlib.suppress(HTTPException):
                await _snippet_file(request, session, cluster, body.node, store, snippet_name, None)
        raise
    await _audit(request, session, "deploy_started", cluster, str(body.vmid), audit_payload)
    exit_status = await _wait_task(request, key, body.node, upid)
    if not step("create", exit_status == "OK", "" if exit_status == "OK" else exit_status):
        if vendor and store:
            with contextlib.suppress(HTTPException):
                await _snippet_file(request, session, cluster, body.node, store, snippet_name, None)
        return result | {"upid": upid}
    try:
        current = (await _call(request, key, "GET", f"{base}/{body.vmid}/config")).get("scsi0")
        have = deploy.config_size_mib(current)
        if have is not None and size_gb * 1024 <= have:
            step("resize", True, "kept: the image is already that size or larger")
        else:
            await _call(
                request, key, "PUT", f"{base}/{body.vmid}/resize",
                data={"disk": "scsi0", "size": f"{size_gb}G"},
            )  # fmt: skip
            step("resize", True, f"{size_gb} GB")
        if body.start:
            result["upid"] = await _call(request, key, "POST", f"{base}/{body.vmid}/status/start")
            step("start", True)
    except HTTPException as exc:
        step(
            "resize" if not any(s["step"] == "resize" for s in steps) else "start",
            False,
            str(exc.detail),
        )
        return result
    result["ok"] = True
    return result


# ---------------------------------------------------------------- guests


@router.get("/{key}/guests/{node}/{kind}/{vmid}")
async def guest(
    request: Request,
    key: uuid.UUID,
    node: str,
    kind: GuestType,
    vmid: Annotated[int, Path(ge=1, le=999_999_999)],
    _: Reader,
) -> dict[str, Any]:
    current, config, snapshots = await asyncio.gather(
        _call(request, key, "GET", _guest_path(node, kind, vmid, "status", "current")),
        _call(request, key, "GET", _guest_path(node, kind, vmid, "config")),
        _call(request, key, "GET", _guest_path(node, kind, vmid, "snapshot")),
    )
    return {
        "status": {
            k: current.get(k)
            for k in (
                "status",
                "qmpstatus",
                "name",
                "uptime",
                "cpu",
                "cpus",
                "mem",
                "maxmem",
                "disk",
                "maxdisk",
                "netin",
                "netout",
                "ha",
                "lock",
                "agent",
            )
        },
        "config": {k: v for k, v in sorted(config.items()) if k not in HIDDEN_CONFIG},
        "serial": any(k.startswith("serial") for k in config) if kind == "qemu" else True,
        "snapshots": sorted(
            (
                {
                    "name": s.get("name"),
                    "description": (s.get("description") or "").strip(),
                    "time": s.get("snaptime"),
                    "parent": s.get("parent"),
                    "vmstate": bool(s.get("vmstate")),
                    "current": s.get("name") == "current",
                }
                for s in snapshots
            ),
            key=lambda s: (s["current"], s["time"] or 0),
        ),
    }


@router.post("/{key}/guests/{node}/{kind}/{vmid}/status/{action}")
async def power(
    request: Request,
    key: uuid.UUID,
    node: str,
    kind: GuestType,
    vmid: int,
    action: PowerAction,
    session: Manager,
) -> dict[str, str]:
    cluster = await _cluster(request, key)
    upid = await _call(request, key, "POST", _guest_path(node, kind, vmid, "status", action))
    await _audit(request, session, action, cluster, str(vmid), {"node": node, "type": kind})
    return {"upid": upid, "node": node}


class SnapshotIn(BaseModel):
    name: str = Field(pattern=SNAPSHOT)
    description: str | None = Field(default=None, max_length=500)
    vmstate: bool = False  # qemu only: include RAM


@router.post("/{key}/guests/{node}/{kind}/{vmid}/snapshots")
async def snapshot_create(
    request: Request,
    key: uuid.UUID,
    node: str,
    kind: GuestType,
    vmid: int,
    body: SnapshotIn,
    session: Manager,
) -> dict[str, str]:
    cluster = await _cluster(request, key)
    data: dict[str, Any] = {"snapname": body.name, "description": body.description}
    if kind == "qemu":
        data["vmstate"] = body.vmstate
    upid = await _call(request, key, "POST", _guest_path(node, kind, vmid, "snapshot"), data=data)
    await _audit(request, session, "snapshot_created", cluster, str(vmid), {"snapshot": body.name})
    return {"upid": upid, "node": node}


@router.delete("/{key}/guests/{node}/{kind}/{vmid}/snapshots/{name}")
async def snapshot_delete(
    request: Request,
    key: uuid.UUID,
    node: str,
    kind: GuestType,
    vmid: int,
    name: str,
    session: Manager,
) -> dict[str, str]:
    if not re.match(SNAPSHOT, name):
        raise HTTPException(422, "invalid_snapshot")
    cluster = await _cluster(request, key)
    upid = await _call(request, key, "DELETE", _guest_path(node, kind, vmid, "snapshot", name))
    await _audit(request, session, "snapshot_deleted", cluster, str(vmid), {"snapshot": name})
    return {"upid": upid, "node": node}


@router.post("/{key}/guests/{node}/{kind}/{vmid}/snapshots/{name}/rollback")
async def snapshot_rollback(
    request: Request,
    key: uuid.UUID,
    node: str,
    kind: GuestType,
    vmid: int,
    name: str,
    session: Manager,
) -> dict[str, str]:
    if not re.match(SNAPSHOT, name):
        raise HTTPException(422, "invalid_snapshot")
    cluster = await _cluster(request, key)
    upid = await _call(
        request, key, "POST", _guest_path(node, kind, vmid, "snapshot", name, "rollback")
    )
    await _audit(request, session, "snapshot_rollback", cluster, str(vmid), {"snapshot": name})
    return {"upid": upid, "node": node}


class CloneIn(BaseModel):
    newid: int = Field(ge=100, le=999_999_999)
    name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")
    target: NodeName | None = None
    full: bool = True


@router.post("/{key}/guests/{node}/{kind}/{vmid}/clone")
async def clone(
    request: Request,
    key: uuid.UUID,
    node: str,
    kind: GuestType,
    vmid: int,
    body: CloneIn,
    session: Manager,
) -> dict[str, str]:
    cluster = await _cluster(request, key)
    data: dict[str, Any] = {"newid": body.newid, "target": body.target, "full": body.full}
    data["name" if kind == "qemu" else "hostname"] = body.name
    upid = await _call(request, key, "POST", _guest_path(node, kind, vmid, "clone"), data=data)
    await _audit(request, session, "cloned", cluster, str(vmid), body.model_dump())
    return {"upid": upid, "node": node}


class MigrateIn(BaseModel):
    target: NodeName
    online: bool = True  # qemu: live migration; lxc: restart migration


@router.post("/{key}/guests/{node}/{kind}/{vmid}/migrate")
async def migrate(
    request: Request,
    key: uuid.UUID,
    node: str,
    kind: GuestType,
    vmid: int,
    body: MigrateIn,
    session: Manager,
) -> dict[str, str]:
    if body.target == node:
        raise HTTPException(422, "same_node")
    cluster = await _cluster(request, key)
    data: dict[str, Any] = {"target": body.target}
    data["online" if kind == "qemu" else "restart"] = body.online
    upid = await _call(request, key, "POST", _guest_path(node, kind, vmid, "migrate"), data=data)
    await _audit(
        request, session, "migrated", cluster, str(vmid), {"from": node, **body.model_dump()}
    )
    return {"upid": upid, "node": node}


# ---------------------------------------------------------------- tasks


def _upid(upid: str) -> str:
    if len(upid) > 300 or not UPID.match(upid):
        raise HTTPException(422, "invalid_upid")
    return quote(upid, safe="")


@router.get("/{key}/tasks")
async def tasks(request: Request, key: uuid.UUID, _: Reader) -> list[dict[str, Any]]:
    rows = await _call(request, key, "GET", "/cluster/tasks")
    keys = ("upid", "node", "type", "id", "user", "status", "starttime", "endtime")
    return [{k: t.get(k) for k in keys} for t in rows[:100]]


@router.get("/{key}/tasks/{node}/{upid}")
async def task(request: Request, key: uuid.UUID, node: str, upid: str, _: Reader) -> dict[str, Any]:
    base = f"/nodes/{_node(node)}/tasks/{_upid(upid)}"
    status, lines = await asyncio.gather(
        _call(request, key, "GET", f"{base}/status"),
        _call(request, key, "GET", f"{base}/log", params={"limit": 500}),
    )
    return {
        "status": status.get("status"),  # running | stopped
        "exitstatus": status.get("exitstatus"),  # OK | error text, when stopped
        "type": status.get("type"),
        "id": status.get("id"),
        "starttime": status.get("starttime"),
        "log": [line.get("t", "") for line in sorted(lines, key=lambda x: x.get("n", 0))],
    }


# ---------------------------------------------------------------- backup audit


@router.get("/{key}/backups")
async def backup_audit(
    request: Request,
    key: uuid.UUID,
    _: Reader,
    max_age_h: Annotated[int | None, Query(ge=1, le=24 * 90)] = None,
) -> dict[str, Any]:
    try:
        return await backup_collect(
            _access(request), str(key), max_age_h * 3600 if max_age_h else None
        )
    except PveError as exc:
        raise _http(exc) from None


# ---------------------------------------------------------------- console


@router.websocket("/console/ws")
async def console_ws(
    ws: WebSocket,
    node_id: uuid.UUID,
    pvenode: str,
    kind: Literal["qemu", "lxc", "node"],
    vmid: int | None = None,
    cols: Annotated[int, Query(ge=10, le=500)] = 100,
    rows: Annotated[int, Query(ge=5, le=200)] = 30,
) -> None:
    """xterm.js console through PVE termproxy: serial console of a VM (needs a serial port),
    LXC console, or a PVE node shell (also needs ssh.connect). Same browser protocol as the SSH
    terminal; audited at start and end."""
    await ws.accept()
    session = await _ws_session(ws, "proxmox.console")
    if session is None:
        return
    async with ws.app.state.engine.connect() as conn:
        if not await node_scope.allows(conn, session, node_id):
            return await _close(ws, "not_found", 4404)
    if kind == "node" and "ssh.connect" not in session.permissions:
        return await _close(ws, "forbidden", 4403)
    if not re.match(PVE_NODE, pvenode) or (kind != "node" and not vmid):
        return await _close(ws, "invalid_target", 4400)
    access = _access(ws)
    try:
        cluster = await access.cluster(str(node_id))
        client = await access.client_for(str(node_id))
        base = f"/nodes/{pvenode}" if kind == "node" else f"/nodes/{pvenode}/{kind}/{vmid}"
        proxy = await client.post(f"{base}/termproxy")
        headers = await client.headers(unsafe=False)
    except PveError as exc:
        return await _close(ws, exc.code if not exc.detail else f"{exc.code}:{exc.detail}", 4502)
    query = urlencode({"port": proxy["port"], "vncticket": proxy["ticket"]})
    url = f"wss://{client.host}:{client.port}/api2/json{base}/vncwebsocket?{query}"
    target = f"{cluster.name}/{pvenode}" + (f"/{vmid}" if vmid else "")
    ip = ws.client.host if ws.client else None

    async def audit_event(action: str, payload: dict[str, Any]) -> None:
        async with ws.app.state.engine.begin() as db:
            await audit.append(
                db,
                action=action,
                actor_id=session.user_id,
                actor_name=session.username,
                source_ip=ip,
                target_type="proxmox",
                target_id=target,
                payload=payload,
            )

    ctx: ssl.SSLContext = ssl_context(client.verify)
    try:
        upstream = await ws_connect(
            url,
            ssl=ctx,
            additional_headers=headers,
            subprotocols=["binary"],  # type: ignore[list-item]
            max_size=None,
            open_timeout=15,
        )
        await upstream.send(f"{proxy['user']}:{proxy['ticket']}\n")
    except (OSError, WebSocketException, TimeoutError):
        return await _close(ws, "pve_console_failed", 4502)

    started = time.monotonic()
    await audit_event("proxmox.console_started", {"type": kind})
    await ws.send_text(
        json.dumps({"type": "connected", "user": f"{proxy['user']} · {target}", "recorded": False})
    )

    async def resize(c: int, r: int) -> None:
        await upstream.send(f"1:{c}:{r}:")

    async def to_browser() -> str:
        first = True
        async for msg in upstream:
            data = msg.encode() if isinstance(msg, str) else msg
            if first:
                first = False
                if data.startswith(b"OK"):  # termproxy accepted the ticket
                    data = data[2:]
                    await resize(cols, rows)
            if data:
                await ws.send_bytes(data)
        return "exited"

    async def from_browser() -> str:
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive(), CONSOLE_IDLE_S)
            except TimeoutError:
                return "idle"
            if msg["type"] == "websocket.disconnect":
                return "closed"
            try:
                data = json.loads(msg.get("text") or "{}")
            except ValueError:
                continue
            if data.get("type") == "input" and isinstance(data.get("data"), str):
                text = data["data"][:65536]
                await upstream.send(f"0:{len(text.encode())}:{text}")
            elif data.get("type") == "resize":
                with contextlib.suppress(TypeError, ValueError, KeyError):
                    await resize(int(data["cols"]), int(data["rows"]))

    async def keepalive() -> str:
        while True:
            await asyncio.sleep(30)
            await upstream.send("2")

    tasks = [asyncio.create_task(c) for c in (to_browser(), from_browser(), keepalive())]
    reason = "error"
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        reason = next(iter(done)).result()
    except WebSocketException:
        reason = "upstream_closed"
    except Exception:
        log.exception("proxmox console failed")
    finally:
        for t in tasks:
            t.cancel()
        with contextlib.suppress(Exception):
            await upstream.close()
        await audit_event(
            "proxmox.console_ended",
            {"type": kind, "reason": reason, "duration_s": round(time.monotonic() - started)},
        )
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await ws.send_text(json.dumps({"type": "closed", "reason": reason}))
            await ws.close()


# ---------------------------------------------------------------- graphical console (noVNC)


def _vnc_tickets(app: Any) -> dict[str, dict[str, Any]]:
    if not hasattr(app.state, "vnc_tickets"):
        app.state.vnc_tickets = {}
    tickets: dict[str, dict[str, Any]] = app.state.vnc_tickets
    return tickets


class VncRequest(BaseModel):
    pvenode: NodeName
    vmid: int = Field(ge=100, le=999_999_999)


@router.post("/{key}/console/vnc", responses={404: {}, 502: {}})
async def vnc_ticket(
    key: uuid.UUID, body: VncRequest, request: Request, session: Console
) -> dict[str, Any]:
    """Opens a VNC proxy for a VM on PVE and returns a one-time `token` for the web socket
    `/console/vnc/ws` and the `password` noVNC needs for the RFB handshake (PVE's own ticket,
    valid for this one proxy only). The browser opens the socket right away."""
    access = _access(request)
    try:
        client = await access.client_for(str(key))
        proxy = await client.post(
            f"/nodes/{body.pvenode}/qemu/{body.vmid}/vncproxy", {"websocket": True}
        )
    except PveError as exc:
        raise _http(exc) from None
    tickets = _vnc_tickets(request.app)
    now = time.monotonic()
    for k in [k for k, v in tickets.items() if v["expires"] < now]:
        del tickets[k]
    token = secrets.token_urlsafe(24)
    tickets[token] = {
        "expires": now + VNC_TICKET_TTL_S,
        "user_id": session.user_id,
        "key": str(key),
        "pvenode": body.pvenode,
        "vmid": body.vmid,
        "port": proxy["port"],
        "ticket": proxy["ticket"],
        "user": proxy["user"],
    }
    return {"token": token, "password": proxy["ticket"]}


@router.websocket("/console/vnc/ws")
async def vnc_ws(ws: WebSocket, token: str) -> None:
    """Relays the RFB stream between noVNC and PVE's `vncwebsocket` (binary frames, untouched).
    The token comes from `vnc_ticket`, is single-use and belongs to the user who asked for it.
    Audited at start and end."""
    await ws.accept(subprotocol="binary" if "binary" in ws.scope.get("subprotocols", []) else None)
    session = await _ws_session(ws, "proxmox.console")
    if session is None:
        return
    tickets = _vnc_tickets(ws.app)
    grant = tickets.pop(token, None)
    if grant is None or grant["expires"] < time.monotonic() or grant["user_id"] != session.user_id:
        return await _close(ws, "invalid_token", 4400)
    async with ws.app.state.engine.connect() as conn:
        if not await node_scope.allows(conn, session, uuid.UUID(grant["key"])):
            return await _close(ws, "not_found", 4404)
    access = _access(ws)
    try:
        cluster = await access.cluster(grant["key"])
        client = await access.client_for(grant["key"])
        headers = await client.headers(unsafe=False)
    except PveError as exc:
        return await _close(ws, exc.code, 4502)
    base = f"/nodes/{grant['pvenode']}/qemu/{grant['vmid']}"
    query = urlencode({"port": grant["port"], "vncticket": grant["ticket"]})
    url = f"wss://{client.host}:{client.port}/api2/json{base}/vncwebsocket?{query}"
    target = f"{cluster.name}/{grant['pvenode']}/{grant['vmid']}"
    ip = ws.client.host if ws.client else None

    async def audit_event(action: str, payload: dict[str, Any]) -> None:
        async with ws.app.state.engine.begin() as db:
            await audit.append(
                db,
                action=action,
                actor_id=session.user_id,
                actor_name=session.username,
                source_ip=ip,
                target_type="proxmox",
                target_id=target,
                payload=payload,
            )

    try:
        upstream = await ws_connect(
            url,
            ssl=ssl_context(client.verify),
            additional_headers=headers,
            subprotocols=["binary"],  # type: ignore[list-item]
            max_size=None,
            open_timeout=15,
        )
    except (OSError, WebSocketException, TimeoutError):
        return await _close(ws, "pve_console_failed", 4502)

    started = time.monotonic()
    await audit_event("proxmox.console_started", {"type": "vnc"})

    async def to_browser() -> str:
        async for msg in upstream:
            await ws.send_bytes(msg.encode() if isinstance(msg, str) else msg)
        return "exited"

    async def from_browser() -> str:
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive(), CONSOLE_IDLE_S)
            except TimeoutError:
                return "idle"
            if msg["type"] == "websocket.disconnect":
                return "closed"
            data = msg.get("bytes")
            if data:
                await upstream.send(data)

    tasks = [asyncio.create_task(c) for c in (to_browser(), from_browser())]
    reason = "error"
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        reason = next(iter(done)).result()
    except WebSocketException:
        reason = "upstream_closed"
    except Exception:
        log.exception("proxmox vnc console failed")
    finally:
        for t in tasks:
            t.cancel()
        with contextlib.suppress(Exception):
            await upstream.close()
        await audit_event(
            "proxmox.console_ended",
            {"type": "vnc", "reason": reason, "duration_s": round(time.monotonic() - started)},
        )
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await ws.close()
