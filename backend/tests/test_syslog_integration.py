"""Syslog from a socket to the API: attribution, storage, search, retention.

Real database + lldap (scripts/integration-test.sh).
"""

import asyncio
import socket
from typing import Any

import pytest
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from janus_ops.db import alembic_config
from janus_ops.monitoring import syslog

from ._it import CONFIGURED, DB_URL, run_sql, signed_in

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CONFIGURED, reason="test database / lldap not configured"),
]


@pytest.fixture(scope="module", autouse=True)
def schema() -> None:
    command.upgrade(alembic_config(DB_URL), "head")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def send_and_store(port: int) -> syslog.Receiver:
    engine = create_async_engine(DB_URL)
    receiver = syslog.Receiver(engine, "127.0.0.1", port, keep_days=30, rate_per_min=100)
    try:
        await receiver.open()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.sendto(b"<11>Dec 23 10:00:00 h app: over udp 100%", ("127.0.0.1", port))
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"<14>1 - h cron - - - over tcp\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        for _ in range(100):
            if receiver.queue.qsize() == 2:
                break
            await asyncio.sleep(0.02)
        receiver.accept("192.0.2.99", b"<14>a stranger")
        await receiver.flush()
        await receiver.prune()
    finally:
        receiver.close()
        await engine.dispose()
    return receiver


def test_messages_are_attributed_stored_and_searched() -> None:
    with signed_in("bob") as op:
        r = op.post(
            "/api/v1/nodes",
            json={"name": "syslog-sender", "address": "127.0.0.1", "environment": "lab"},
        )
        assert r.status_code == 201, r.text
        node_id = r.json()["id"]
        try:
            receiver = asyncio.run(send_and_store(free_port()))
            assert (receiver.received, receiver.dropped) == (2, 1)

            def search(**params: Any) -> list[str]:
                found = op.get("/api/v1/syslog", params={"node_id": node_id, **params})
                assert found.status_code == 200, found.text
                return [m["message"] for m in found.json()]

            assert sorted(search()) == ["over tcp", "over udp 100%"]
            assert search(severity=3) == ["over udp 100%"]
            assert search(q="100%") == ["over udp 100%"] and search(q="CRON") == ["over tcp"]
            first = op.get("/api/v1/syslog", params={"node_id": node_id, "limit": 1}).json()[0]
            older = search(before=first["received_at"], before_id=first["id"])
            assert len(older) == 1 and older[0] != first["message"]
            assert op.get("/api/v1/syslog/status").json()["size_bytes"] > 0
            # compressed messages are still found
            run_sql("SELECT compress_chunk(c) FROM show_chunks('syslog_message') c")
            assert len(search(q="over")) == 2
            assert [h["name"] for h in op.get("/api/v1/syslog/hosts").json()] == ["syslog-sender"]
        finally:
            assert op.delete(f"/api/v1/nodes/{node_id}").status_code == 204
        assert search() == []
        assert op.get("/api/v1/syslog/hosts").json() == []


async def read_keep_days() -> list[tuple[bool, int]]:
    engine = create_async_engine(DB_URL)
    receiver = syslog.Receiver(engine, "127.0.0.1", 0, keep_days=45, rate_per_min=100)
    try:
        return [(await receiver.load_keep_days(), receiver.keep_days) for _ in range(2)]
    finally:
        await engine.dispose()


def test_retention_is_set_from_the_console() -> None:
    run_sql("UPDATE syslog_settings SET keep_days = NULL")
    # nothing chosen: the environment of the receiver applies
    assert asyncio.run(read_keep_days()) == [(False, 45), (False, 45)]
    with signed_in("bob") as op:
        assert op.get("/api/v1/syslog/status").json()["keep_days"] == 30
        assert op.put("/api/v1/syslog/settings", json={"keep_days": 7}).status_code == 403
    with signed_in("alice") as admin:
        assert admin.put("/api/v1/syslog/settings", json={"keep_days": 0}).status_code == 422
        assert admin.put("/api/v1/syslog/settings", json={"keep_days": 7}).status_code == 204
        assert admin.get("/api/v1/syslog/status").json()["keep_days"] == 7
    assert asyncio.run(read_keep_days()) == [(True, 7), (False, 7)]
    run_sql("UPDATE syslog_settings SET keep_days = NULL")
