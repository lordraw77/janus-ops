"""/api/v1/proxmox/ci-profiles: cloud-init profiles for the VM deploy (see `ci_profile`).

Reading needs inventory.read, changing needs proxmox.manage. Every change is audited (name and
which blocks are on, never the content: certificates and proxy URLs belong to the owner).
"""

import json
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from janus_ops.admin.common import record
from janus_ops.auth.deps import require_permission
from janus_ops.auth.sessions import Session
from janus_ops.proxmox import ci_profile as cp
from janus_ops.proxmox.ci_profile import Blocks, Family, ProfileError

router = APIRouter(prefix="/ci-profiles", tags=["proxmox"])
Reader = Annotated[Session, Depends(require_permission("inventory.read"))]
Manager = Annotated[Session, Depends(require_permission("proxmox.manage"))]
# fixed column list, no user input reaches the SQL text (hence the S608 marks below)
COLUMNS = "id, name, description, family, blocks, updated_at"


def _row(r: Any) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "name": r.name,
        "description": r.description,
        "family": r.family,
        "blocks": Blocks.model_validate(r.blocks).model_dump(),  # blocks added later get defaults
        "updated_at": r.updated_at.isoformat(),
    }


def _fail(exc: ProfileError) -> HTTPException:
    return HTTPException(422, exc.code if not exc.detail else f"{exc.code}:{exc.detail}")


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    family: Family
    blocks: Blocks


class YamlIn(BaseModel):
    yaml: str = Field(max_length=cp.MAX_YAML_BYTES)


class RenderIn(BaseModel):
    family: Family
    blocks: Blocks
    user: str | None = Field(default=None, max_length=32)


@router.get("")
async def list_profiles(request: Request, _: Reader) -> list[dict[str, Any]]:
    async with request.app.state.engine.connect() as conn:
        rows = await conn.execute(
            text(f"SELECT {COLUMNS} FROM pve_ci_profile ORDER BY lower(name)")  # noqa: S608
        )
        return [_row(r) for r in rows]


@router.post("/parse")
async def parse(body: YamlIn, _: Manager) -> dict[str, Any]:
    """Read a cloud-config file and say what it contains as blocks. Nothing is saved."""
    try:
        return cp.parse_yaml(body.yaml)
    except ProfileError as exc:
        raise _fail(exc) from None


@router.post("/render")
async def render(body: RenderIn, _: Reader) -> dict[str, str | None]:
    """The YAML the VM would receive (the preview in the deploy form)."""
    try:
        return {"yaml": cp.render(body.blocks, body.family, body.user)}
    except ProfileError as exc:
        raise _fail(exc) from None


@router.get("/{profile_id}")
async def get_profile(request: Request, profile_id: uuid.UUID, _: Reader) -> dict[str, Any]:
    async with request.app.state.engine.connect() as conn:
        row = (
            await conn.execute(
                text(f"SELECT {COLUMNS} FROM pve_ci_profile WHERE id = :id"),  # noqa: S608
                {"id": profile_id},
            )
        ).first()
    if row is None:
        raise HTTPException(404, "profile_not_found")
    return _row(row)


@router.post("", status_code=201)
async def create(request: Request, body: ProfileIn, session: Manager) -> dict[str, Any]:
    try:
        async with request.app.state.engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO pve_ci_profile"  # noqa: S608
                        " (name, description, family, blocks, created_by)"
                        " VALUES (:name, :description, :family,"
                        " CAST(:blocks AS jsonb), :by)"
                        f" RETURNING {COLUMNS}"
                    ),
                    _params(body) | {"by": session.user_id},
                )
            ).one()
    except IntegrityError:
        raise HTTPException(409, "name_taken") from None
    await _audit(request, session, "ci_profile_created", body)
    return _row(row)


@router.put("/{profile_id}")
async def update(
    request: Request, profile_id: uuid.UUID, body: ProfileIn, session: Manager
) -> dict[str, Any]:
    try:
        async with request.app.state.engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "UPDATE pve_ci_profile SET name = :name, description = :description,"  # noqa: S608
                        " family = :family, blocks = CAST(:blocks AS jsonb),"
                        " updated_at = now()"
                        f" WHERE id = :id RETURNING {COLUMNS}"
                    ),
                    _params(body) | {"id": profile_id},
                )
            ).first()
    except IntegrityError:
        raise HTTPException(409, "name_taken") from None
    if row is None:
        raise HTTPException(404, "profile_not_found")
    await _audit(request, session, "ci_profile_updated", body)
    return _row(row)


@router.delete("/{profile_id}", status_code=204)
async def delete(request: Request, profile_id: uuid.UUID, session: Manager) -> None:
    async with request.app.state.engine.begin() as conn:
        name = await conn.scalar(
            text("DELETE FROM pve_ci_profile WHERE id = :id RETURNING name"), {"id": profile_id}
        )
    if name is None:
        raise HTTPException(404, "profile_not_found")
    await record(request, session, "proxmox.ci_profile_deleted", "proxmox", name, {})


def _params(body: ProfileIn) -> dict[str, Any]:
    return {
        "name": body.name.strip(),
        "description": body.description.strip(),
        "family": body.family,
        "blocks": json.dumps(body.blocks.model_dump()),
    }


async def _audit(request: Request, session: Session, action: str, body: ProfileIn) -> None:
    await record(
        request,
        session,
        f"proxmox.{action}",
        "proxmox",
        body.name.strip(),
        {"family": body.family, "blocks": body.blocks.enabled()},
    )
