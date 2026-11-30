"""POST /api/v1/nodes/import: bulk load of nodes from a CSV file.

One row per node. The first row is the header; the delimiter (`,` `;` or tab, whichever Excel wrote)
is detected. Columns, in any order:

    name*  address*  environment  description  tags  groups  parent
    ssh_credential  ssh_port  ssh_user

`*` is required. `tags` and `groups` hold several values separated by `|` (also by `,` or `;`
when that is not the file's delimiter). `parent` is the name of another node, in the file or
already in the inventory. `ssh_credential` is the name of a vault credential; with it the row also
gets the ssh capability (`ssh_port` default 22, `ssh_user` optional). Without a credential no
capability is set: ssh needs one.

- `mode=skip` leaves the nodes that exist (same name, case-insensitive) untouched; `mode=update`
  changes the ones named in the file, only in the columns that are not empty.
- Each row is its own savepoint: a bad row is reported with a reason and the rest goes on. A dry run
  does everything and rolls back, so the report is what the real import would do.
- Parents may come after their children in the file: rows are ordered so a parent goes first; a
  loop is reported on its rows.
- The scope of the user applies: a row that would leave it is refused.
"""

import csv
import io
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from janus_ops import scope as node_scope
from janus_ops.admin.common import record
from janus_ops.inventory import nodes as nodes_api
from janus_ops.inventory.nodes import CapabilityIn, NodeIn

router = APIRouter(prefix="/nodes", tags=["inventory"])

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
COLUMNS = (
    "name",
    "address",
    "environment",
    "description",
    "tags",
    "groups",
    "parent",
    "ssh_credential",
    "ssh_port",
    "ssh_user",
)
ALIASES = {"host": "address", "ip": "address", "env": "environment", "ssh_username": "ssh_user"}
DELIMITERS = ",;\t"


class BulkError(Exception):
    """The file as a whole cannot be used (not one row)."""


class Row(BaseModel):
    line: int  # line of the file (header is 1)
    cells: dict[str, str]


class ImportIn(BaseModel):
    content: str = Field(max_length=MAX_BYTES)
    mode: Literal["skip", "update"] = "skip"
    dry_run: bool = False


def detect_delimiter(header: str) -> str:
    counts = {d: header.count(d) for d in DELIMITERS}
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] else ","


def parse(content: str) -> tuple[list[Row], str]:
    """The rows of the file and its delimiter. Raises BulkError for a file that is unusable."""
    content = content.lstrip("﻿")
    if len(content.encode()) > MAX_BYTES:
        raise BulkError("import_too_large")
    first = next((ln for ln in content.splitlines() if ln.strip()), "")
    if not first:
        raise BulkError("empty_file")
    delimiter = detect_delimiter(first)
    reader = csv.reader(io.StringIO(content), delimiter=delimiter)
    header: list[str] | None = None
    rows: list[Row] = []
    for number, record_ in enumerate(reader, start=1):
        if not any(c.strip() for c in record_):
            continue
        if header is None:
            header = [ALIASES.get(h.strip().lower(), h.strip().lower()) for h in record_]
            unknown = [h for h in header if h not in COLUMNS]
            if unknown:
                raise BulkError(f"unknown_column:{unknown[0]}")
            if len(set(header)) != len(header):
                raise BulkError("duplicate_column")
            missing = [c for c in ("name", "address") if c not in header]
            if missing:
                raise BulkError(f"missing_column:{missing[0]}")
            continue
        if len(rows) >= MAX_ROWS:
            raise BulkError("too_many_rows")
        cells = {h: (record_[i].strip() if i < len(record_) else "") for i, h in enumerate(header)}
        rows.append(Row(line=number, cells=cells))
    if not rows:
        raise BulkError("no_rows")
    return rows, delimiter


def _split(value: str, delimiter: str) -> list[str]:
    seps = "|" + "".join(c for c in ",;" if c != delimiter)
    for s in seps[1:]:
        value = value.replace(s, "|")
    return [p.strip() for p in value.split("|") if p.strip()]


def _node_in(row: Row, delimiter: str, fields: dict[str, Any]) -> NodeIn:
    """The NodeIn of a row (what the cells say; the parent and the capability are added later)."""
    c = row.cells
    data: dict[str, Any] = {"name": c.get("name", ""), "address": c.get("address", "")}
    if c.get("environment"):
        data["environment"] = c["environment"].lower()
    if c.get("description"):
        data["description"] = c["description"]
    if c.get("tags"):
        data["tags"] = _split(c["tags"], delimiter)
    if c.get("groups"):
        data["groups"] = _split(c["groups"], delimiter)
    data.update(fields)
    try:
        return NodeIn.model_validate(data)
    except ValidationError as exc:
        err = exc.errors()[0]
        loc = ".".join(str(p) for p in err["loc"])
        raise HTTPException(422, f"invalid:{loc}") from None


async def _ssh_capability(conn: AsyncConnection, row: Row) -> CapabilityIn | None:
    c = row.cells
    if not (c.get("ssh_credential") or c.get("ssh_port") or c.get("ssh_user")):
        return None
    config: dict[str, Any] = {}
    if c.get("ssh_port"):
        if not c["ssh_port"].isdigit():
            raise HTTPException(422, "invalid:ssh_port")
        config["port"] = int(c["ssh_port"])
    if c.get("ssh_user"):
        config["username"] = c["ssh_user"]
    credential_id: uuid.UUID | None = None
    if c.get("ssh_credential"):
        credential_id = await conn.scalar(
            text("SELECT id FROM credential WHERE lower(name) = lower(:n)"),
            {"n": c["ssh_credential"]},
        )
        if credential_id is None:
            raise HTTPException(422, f"unknown_credential:{c['ssh_credential']}")
    return CapabilityIn(kind="ssh", config=config, credential_id=credential_id)


async def _parent_id(conn: AsyncConnection, name: str) -> uuid.UUID:
    found = await conn.scalar(
        text("SELECT id FROM node WHERE lower(name) = lower(:n)"), {"n": name}
    )
    if found is None:
        raise HTTPException(422, f"unknown_parent:{name}")
    return found  # type: ignore[no-any-return]


async def _capabilities_with_ssh(
    conn: AsyncConnection, node_id: uuid.UUID, ssh: CapabilityIn
) -> list[CapabilityIn]:
    """The capabilities of an existing node with its ssh one replaced (the others stay)."""
    rows = (
        await conn.execute(
            text(
                "SELECT kind, enabled, config, credential_id FROM node_capability"
                " WHERE node_id = :id AND kind <> 'ssh'"
            ),
            {"id": node_id},
        )
    ).all()
    kept = [
        CapabilityIn(kind=r.kind, enabled=r.enabled, config=r.config, credential_id=r.credential_id)
        for r in rows
    ]
    return [*kept, ssh]


async def _apply(conn: AsyncConnection, session: Any, row: Row, delimiter: str, mode: str) -> str:
    """Create or update one node (inside the caller's savepoint). Returns the outcome."""
    name = row.cells.get("name", "")
    if not name or not row.cells.get("address"):
        raise HTTPException(422, "name_and_address_required")
    existing = await conn.scalar(
        text("SELECT id FROM node WHERE lower(name) = lower(:n)"), {"n": name}
    )
    if existing is not None and mode == "skip":
        return "skipped"
    ssh = await _ssh_capability(conn, row)
    parent = row.cells.get("parent")
    parent_id = await _parent_id(conn, parent) if parent else None
    if existing is None:
        fields: dict[str, Any] = {}
        if ssh:
            fields["capabilities"] = [ssh]
        body = _node_in(row, delimiter, fields)
        environment = body.environment or "prod"
        await nodes_api._check_environment(conn, environment)
        node_id = uuid.uuid4()
        if parent_id:
            await nodes_api._check_parent(conn, node_id, parent_id)
        await conn.execute(
            text(
                "INSERT INTO node (id, name, address, environment, parent_id, description,"
                " created_by) VALUES (:id, :n, :a, :e, :p, :d, CAST(:by AS uuid))"
            ),
            {
                "id": node_id,
                "n": body.name,
                "a": body.address,
                "e": environment,
                "p": parent_id,
                "d": body.description,
                "by": session.user_id,
            },
        )
        await nodes_api._write_relations(conn, node_id, body)
        if not await node_scope.allows(conn, session, node_id):
            raise HTTPException(403, "out_of_scope")
        return "created"
    # update: only the columns that are not empty
    if not await node_scope.allows(conn, session, existing):
        raise HTTPException(403, "out_of_scope")
    fields = {}
    if ssh:
        fields["capabilities"] = await _capabilities_with_ssh(conn, existing, ssh)
    body = _node_in(row, delimiter, fields)
    if parent_id:
        await nodes_api._check_parent(conn, existing, parent_id)
    sets = {"address": body.address}
    if row.cells.get("environment"):
        await nodes_api._check_environment(conn, body.environment or "prod")
        sets["environment"] = body.environment
    if row.cells.get("description"):
        sets["description"] = body.description
    if parent_id:
        sets["parent_id"] = parent_id  # type: ignore[assignment]
    for column, value in sets.items():
        await conn.execute(
            text(f"UPDATE node SET {column} = :v WHERE id = :id"),  # noqa: S608
            {"v": value, "id": existing},
        )
    await conn.execute(text("UPDATE node SET updated_at = now() WHERE id = :id"), {"id": existing})
    await nodes_api._write_relations(conn, existing, body)
    if not await node_scope.allows(conn, session, existing):
        raise HTTPException(403, "out_of_scope")  # it would leave their scope
    return "updated"


def _order(rows: list[Row]) -> tuple[list[Row], list[Row]]:
    """Rows with a parent that is in the file go after it. Returns (ordered, in a loop)."""
    pending = list(rows)
    in_file = {r.cells.get("name", "").lower() for r in rows}
    done: set[str] = set()
    ordered: list[Row] = []
    while pending:
        progress = False
        rest: list[Row] = []
        for r in pending:
            parent = r.cells.get("parent", "").lower()
            if not parent or parent not in in_file or parent in done:
                ordered.append(r)
                done.add(r.cells.get("name", "").lower())
                progress = True
            else:
                rest.append(r)
        if not progress:
            return ordered, rest
        pending = rest
    return ordered, []


async def run(
    conn: AsyncConnection, session: Any, rows: list[Row], delimiter: str, mode: str
) -> list[dict[str, Any]]:
    """Apply the rows; one entry per row, in file order."""
    seen: dict[str, int] = {}
    report: dict[int, dict[str, Any]] = {}
    todo: list[Row] = []
    for r in rows:
        key = r.cells.get("name", "").lower()
        if key and key in seen:
            report[r.line] = _entry(r, "error", f"duplicate_in_file:line {seen[key]}")
        else:
            seen[key] = r.line
            todo.append(r)
    ordered, looped = _order(todo)
    for r in looped:
        report[r.line] = _entry(r, "error", "parent_cycle")
    for r in ordered:
        try:
            async with conn.begin_nested():
                outcome = await _apply(conn, session, r, delimiter, mode)
            report[r.line] = _entry(r, outcome)
        except HTTPException as exc:
            report[r.line] = _entry(r, "error", str(exc.detail))
    return [report[r.line] for r in rows]


def _entry(row: Row, status: str, error: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"line": row.line, "name": row.cells.get("name", ""), "status": status}
    if error:
        out["error"] = error
    return out


@router.post("/import", responses={413: {}, 422: {}})
async def import_nodes(
    body: ImportIn, request: Request, session: nodes_api.Manager
) -> dict[str, Any]:
    try:
        rows, delimiter = parse(body.content)
    except BulkError as exc:
        raise HTTPException(422, str(exc)) from None
    async with request.app.state.engine.connect() as conn:
        tx = await conn.begin()
        try:
            report = await run(conn, session, rows, delimiter, body.mode)
            if body.dry_run:
                await tx.rollback()
            else:
                await tx.commit()
        except BaseException:
            await tx.rollback()
            raise
    counts = {
        k: sum(1 for r in report if r["status"] == k)
        for k in ("created", "updated", "skipped", "error")
    }
    await record(
        request,
        session,
        "inventory.nodes_import_previewed" if body.dry_run else "inventory.nodes_imported",
        "node",
        "import",
        {"mode": body.mode, **counts},
    )
    return {"dry_run": body.dry_run, "mode": body.mode, **counts, "rows": report}
