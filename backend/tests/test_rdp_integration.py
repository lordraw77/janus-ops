"""RDP gateway (web socket ⇄ guacd) over the API and the database, with a scripted guacd: the
permission, the node scope, the capability and its credential, the parameters guacd receives (taken
from the inventory, never from the browser), the relay, and the audit. Real database + lldap."""

import asyncio
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from starlette.websockets import WebSocketDisconnect

from janus_ops.db import alembic_config
from janus_ops.rdp import guac

from ._it import CONFIGURED, DB_URL, run_sql, signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CONFIGURED, reason="test database / lldap not configured"),
]

ARGS = ["VERSION_1_5_0", "hostname", "port", "username", "password", "domain", "security",
        "ignore-cert", "resize-method"]  # fmt: skip


class FakeGuacd:
    def __init__(self) -> None:
        self.selected: list[str] = []
        self.connects: list[list[str]] = []
        self.received: list[str] = []
        self.port = 0
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()

    async def _serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        reader = guac.Reader(r)
        first = await reader.read(first_only=True)
        assert first is not None
        self.selected.append(guac.parse(first)[1])
        w.write(guac.encode("args", *ARGS).encode())
        await w.drain()
        text = ""
        while "7.connect" not in text:
            part = await reader.read()
            if part is None:
                return
            text += part
        self.connects.append(guac.parse(text[text.index("7.connect") :]))
        w.write((guac.encode("ready", "conn-42") + guac.encode("sync", "1")).encode())
        await w.drain()
        while (data := await reader.read()) is not None:
            self.received.append(data)
            w.write(guac.encode("ack", "ok").encode())
            await w.drain()
        w.close()

    def start(self) -> None:
        async def main() -> None:
            server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            async with server:
                await server.serve_forever()

        threading.Thread(target=lambda: self._loop.run_until_complete(main()), daemon=True).start()
        self._ready.wait(5)


@pytest.fixture(scope="module")
def guacd() -> Iterator[FakeGuacd]:
    fake = FakeGuacd()
    fake.start()
    yield fake


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = alembic_config(DB_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield
    command.downgrade(cfg, "base")


def _ws(c: Any, url: str) -> Any:
    """Handshake with the cookie and origin a browser would send (the test transport is ws://)."""
    headers = {
        "cookie": f"janus_session={c.cookies.get('janus_session', '')}",
        "origin": "https://testserver",
    }
    return c.websocket_connect(url, subprotocols=["guacamole"], headers=headers)


def _make_node(admin: Any, name: str, **cap: Any) -> str:
    cred = admin.post(
        "/api/v1/credentials",
        json={
            "name": f"rdp-{name}",
            "kind": "rdp_password",
            "username": "CORP\\jane",
            "secret": "rdp-pw-1",
        },
    )
    assert cred.status_code == 201, cred.text
    caps = [
        {
            "kind": "rdp",
            "credential_id": cred.json()["id"],
            "config": {"port": 3390, "security": "nla", **cap},
        }
    ]
    r = admin.post(
        "/api/v1/nodes", json={"name": name, "address": "10.9.9.9", "capabilities": caps}
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_a_session_connects_through_guacd_with_the_inventory_parameters(
    guacd: FakeGuacd,
) -> None:
    with signed_in("alice", guacd_addr=f"127.0.0.1:{guacd.port}") as admin:
        node = _make_node(admin, "win-1")
        # nothing about the target travels in the URL but the node id and the screen size
        url = f"/api/v1/rdp/ws?node_id={node}&width=1280&height=800&dpi=96"
        with _ws(admin, url) as ws:
            assert guac.parse(ws.receive_text()) == ["", "conn-42"]
            assert guac.parse(ws.receive_text())[0] == "sync"
            ws.send_text(guac.encode("mouse", "10", "20", "0"))
            assert guac.parse(ws.receive_text()) == ["ack", "ok"]
        # the end of the session is written as the socket closes (before the app shuts down)
        for _ in range(50):
            events = run_sql(
                "SELECT action, target_id FROM audit_event WHERE action LIKE 'rdp.%' ORDER BY id"
            )
            if len(events) == 2:
                break
            time.sleep(0.1)
    assert guacd.selected[-1] == "rdp"
    connect = dict(zip(["VERSION_1_5_0", *ARGS[1:]], guacd.connects[-1][1:], strict=True))
    assert connect["hostname"] == "10.9.9.9" and connect["port"] == "3390"
    assert connect["username"] == "jane" and connect["domain"] == "CORP"  # DOMAIN\user split
    assert connect["password"] == "rdp-pw-1" and connect["security"] == "nla"
    assert connect["ignore-cert"] == "true"
    assert guacd.received[-1] == guac.encode("mouse", "10", "20", "0")
    assert [e[0] for e in events] == ["rdp.started", "rdp.ended"]
    # the password is nowhere in the audit log
    assert "rdp-pw-1" not in str(
        run_sql("SELECT payload FROM audit_event WHERE action LIKE 'rdp.%'")
    )


def test_without_the_permission_or_the_capability_nothing_connects(guacd: FakeGuacd) -> None:
    with signed_in("alice", guacd_addr=f"127.0.0.1:{guacd.port}") as admin:
        node = _make_node(admin, "win-2")
        plain = admin.post("/api/v1/nodes", json={"name": "no-rdp", "address": "10.9.9.10"}).json()[
            "id"
        ]
    before = len(guacd.connects)
    addr = f"127.0.0.1:{guacd.port}"
    with (
        signed_in("carol", guacd_addr=addr) as auditor,  # no rdp.connect
        _ws(auditor, f"/api/v1/rdp/ws?node_id={node}") as ws,
    ):
        assert ws.receive_json()["code"] == "forbidden"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    with (
        signed_in("bob", guacd_addr=addr) as operator,  # has it
        _ws(operator, f"/api/v1/rdp/ws?node_id={plain}") as ws,
    ):
        assert ws.receive_json()["code"] == "no_rdp_capability"
    assert len(guacd.connects) == before


def test_guacd_not_running_is_reported(guacd: FakeGuacd) -> None:
    with signed_in("alice", guacd_addr="127.0.0.1:1") as admin:
        node = _make_node(admin, "win-3")
        with _ws(admin, f"/api/v1/rdp/ws?node_id={node}") as ws:
            assert ws.receive_json()["code"] == "rdp_unavailable"


def test_rdp_config_is_validated() -> None:
    with signed_in("alice") as admin:
        cred = admin.post(
            "/api/v1/credentials",
            json={"name": "rdp-bad", "kind": "rdp_password", "username": "u", "secret": "p"},
        ).json()["id"]
        for config in ({"port": 70000}, {"security": "none"}, {"unknown": 1}):
            r = admin.post(
                "/api/v1/nodes",
                json={
                    "name": "bad-rdp",
                    "address": "10.9.9.11",
                    "capabilities": [{"kind": "rdp", "credential_id": cred, "config": config}],
                },
            )
            assert r.status_code == 422, (config, r.text)
