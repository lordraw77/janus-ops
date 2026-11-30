"""Bulk load of nodes from CSV, end to end. Run with: make test/integration"""

from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient

from janus_ops.db import alembic_config

from ._it import CONFIGURED, DB_URL, signed_in
from .test_vault_unit import openssh_key

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CONFIGURED, reason="test database / lldap not configured"),
]

URL = "/api/v1/nodes/import"


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = alembic_config(DB_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield
    command.downgrade(cfg, "base")


@pytest.fixture(scope="module")
def admin() -> Iterator[TestClient]:
    with signed_in("alice") as c:
        yield c


@pytest.fixture(scope="module")
def auditor() -> Iterator[TestClient]:
    with signed_in("carol") as c:
        yield c


@pytest.fixture(scope="module")
def setup(admin: TestClient) -> None:
    r = admin.post(
        "/api/v1/credentials",
        json={"name": "bulk-key", "kind": "ssh_key", "username": "root", "secret": openssh_key()},
    )
    assert r.status_code == 201, r.text
    assert admin.post("/api/v1/groups", json={"name": "lab"}).status_code == 201


def load(c: TestClient, content: str, **kw: Any) -> dict[str, Any]:
    r = c.post(URL, json={"content": content, **kw})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def node(c: TestClient, name: str) -> dict[str, Any] | None:
    return next((n for n in c.get("/api/v1/nodes").json() if n["name"] == name), None)


FILE = (
    "name;address;environment;tags;groups;parent;ssh_credential;ssh_port\n"
    "vm1;10.1.0.11;prod;web|nginx;lab;gw;bulk-key;2222\n"
    "gw;10.1.0.1;prod;router;;;;\n"
    "bad;not an address;prod;;;;;\n"
    "nope;10.1.0.12;mars;;;;;\n"
    "orphan;10.1.0.13;;;;ghost;;\n"
    "gw;10.1.0.99;;;;;;\n"
)


def test_dry_run_changes_nothing(admin: TestClient, setup: None) -> None:
    r = load(admin, FILE, dry_run=True)
    assert r["dry_run"] is True
    assert (r["created"], r["error"]) == (2, 4)
    assert node(admin, "vm1") is None and node(admin, "gw") is None


def test_import_creates_in_dependency_order_and_reports_bad_rows(
    admin: TestClient, setup: None
) -> None:
    r = load(admin, FILE)
    by_line = {x["line"]: x for x in r["rows"]}
    assert by_line[2]["status"] == "created"  # vm1: its parent gw comes later in the file
    assert by_line[3]["status"] == "created"
    assert by_line[4]["error"] == "invalid:address"
    assert by_line[5]["error"] == "unknown_environment:mars"
    assert by_line[6]["error"] == "unknown_parent:ghost"
    assert by_line[7]["error"].startswith("duplicate_in_file")
    vm = node(admin, "vm1")
    assert vm is not None
    assert vm["tags"] == ["nginx", "web"] and vm["groups"] == ["lab"]
    assert vm["parent"]["name"] == "gw"
    ssh = vm["capabilities"][0]
    assert ssh["config"]["port"] == 2222 and ssh["credential"]["name"] == "bulk-key"
    assert node(admin, "bad") is None  # a bad row leaves nothing behind


def test_skip_leaves_existing_and_update_changes_only_filled_columns(
    admin: TestClient, setup: None
) -> None:
    again = "name,address,description\nvm1,10.1.0.50,changed\nnew1,10.1.0.60,x\n"
    r = load(admin, again)
    assert [x["status"] for x in r["rows"]] == ["skipped", "created"]
    assert node(admin, "vm1")["address"] == "10.1.0.11"  # type: ignore[index]
    r = load(admin, again, mode="update")
    assert [x["status"] for x in r["rows"]] == ["updated", "updated"]
    vm = node(admin, "vm1")
    assert vm is not None
    assert vm["address"] == "10.1.0.50" and vm["description"] == "changed"
    assert vm["tags"] == ["nginx", "web"] and vm["parent"]["name"] == "gw"  # not in the file: kept


def test_unusable_file_and_permissions(admin: TestClient, auditor: TestClient) -> None:
    r = admin.post(URL, json={"content": "name,color\na,b\n"})
    assert (r.status_code, r.json()["detail"]) == (422, "unknown_column:color")
    assert auditor.post(URL, json={"content": "name,address\na,10.9.9.9\n"}).status_code == 403
    assert node(admin, "a") is None
