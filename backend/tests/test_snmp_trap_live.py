"""The trap receiver on loopback: a real v2c trap in, a Trap out; a wrong community is ignored."""

import asyncio
import json
import socket
from typing import Any

from pysnmp.hlapi.v3arch.asyncio import (
    CommunityData,
    ContextData,
    NotificationType,
    ObjectIdentity,
    SnmpEngine,
    UdpTransportTarget,
    send_notification,
)
from pysnmp.proto.rfc1902 import Integer32

from janus_ops.monitoring import snmp_trap


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def send(port: int, community: str) -> None:
    engine = SnmpEngine()
    target = await UdpTransportTarget.create(("127.0.0.1", port))
    note = NotificationType(ObjectIdentity("1.3.6.1.6.3.1.1.5.3")).add_varbinds(
        ("1.3.6.1.2.1.2.2.1.1.7", Integer32(7))
    )
    await send_notification(engine, CommunityData(community), target, ContextData(), "trap", note)
    engine.close_dispatcher()


async def _scenario() -> None:
    port = free_port()
    receiver: Any = snmp_trap.Receiver(None, ["secret-community"], "127.0.0.1", port)  # type: ignore[arg-type]
    receiver.open()
    try:
        await send(port, "wrong-community")
        await send(port, "secret-community")
        trap = await asyncio.wait_for(receiver.queue.get(), timeout=5)
        assert trap.source_ip == "127.0.0.1"
        assert trap.trap_oid == "1.3.6.1.6.3.1.1.5.3"
        assert {"oid": "1.3.6.1.2.1.2.2.1.1.7", "value": "7"} in trap.varbinds
        # the wrong community was never delivered
        await asyncio.sleep(0.3)
        assert receiver.queue.empty()
    finally:
        receiver.close()


def test_a_v2c_trap_reaches_the_queue_with_its_oid_and_payload() -> None:
    asyncio.run(_scenario())


ENGINE_ID = "80001f8880aabbccdd11223344"
V3_USER = "ups"
V3_AUTH = "auth-passphrase-1"
V3_PRIV = "priv-passphrase-1"


async def send_v3(port: int, *, engine_id: str = ENGINE_ID, auth: str = V3_AUTH) -> None:
    from pysnmp.hlapi.v3arch.asyncio import UsmUserData
    from pysnmp.proto.rfc1902 import OctetString

    from janus_ops.monitoring.snmp_poll import AUTH, PRIV

    engine = SnmpEngine(snmpEngineID=OctetString(hexValue=engine_id))
    target = await UdpTransportTarget.create(("127.0.0.1", port))
    note = NotificationType(ObjectIdentity("1.3.6.1.6.3.1.1.5.4")).add_varbinds(
        ("1.3.6.1.2.1.2.2.1.1.9", Integer32(9))
    )
    user = UsmUserData(
        V3_USER,
        authKey=auth,
        privKey=V3_PRIV,
        authProtocol=AUTH["SHA256"],
        privProtocol=PRIV["AES128"],
    )
    await send_notification(engine, user, target, ContextData(), "trap", note)
    engine.close_dispatcher()


async def _v3_scenario() -> None:
    port = free_port()
    entry = {"user": V3_USER, "engine_id": ENGINE_ID, "auth": V3_AUTH, "priv": V3_PRIV}
    users = snmp_trap.parse_v3_users(json.dumps([entry]))
    receiver: Any = snmp_trap.Receiver(None, ["secret-community"], "127.0.0.1", port, users)  # type: ignore[arg-type]
    receiver.open()
    try:
        await send_v3(port, auth="a-different-passphrase")  # wrong key: dropped
        await send_v3(port, engine_id="80001f8880ffffffff00000000")  # not the configured device
        await asyncio.sleep(0.5)
        assert receiver.queue.empty()
        await send_v3(port)
        trap = await asyncio.wait_for(receiver.queue.get(), timeout=5)
        assert trap.version == "v3"
        assert trap.trap_oid == "1.3.6.1.6.3.1.1.5.4"
        assert {"oid": "1.3.6.1.2.1.2.2.1.1.9", "value": "9"} in trap.varbinds
        # a v2c trap on the same socket is still v2c
        await send(port, "secret-community")
        assert (await asyncio.wait_for(receiver.queue.get(), timeout=5)).version == "v2c"
    finally:
        receiver.close()


def test_a_v3_trap_is_accepted_only_with_the_configured_engine_and_keys() -> None:
    asyncio.run(_v3_scenario())


async def _forward_scenario() -> None:
    port_a, port_b = free_port(), free_port()
    manager: Any = snmp_trap.Receiver(None, ["nms-community"], "127.0.0.1", port_b)  # type: ignore[arg-type]
    forwards = snmp_trap.parse_forwards(
        json.dumps([{"host": "127.0.0.1", "port": port_b, "community": "nms-community"}]), port_a
    )
    relay: Any = snmp_trap.Receiver(
        None, ["secret-community"], "127.0.0.1", port_a, forwards=forwards
    )  # type: ignore[arg-type]
    dead = snmp_trap.Forward("127.0.0.1", free_port(), "x")  # nobody listens: skipped
    manager.open()
    relay.open()
    try:
        await send(port_a, "secret-community")
        trap = await asyncio.wait_for(relay.queue.get(), timeout=5)
        relay.forwards = [dead, *forwards]
        assert await relay.forward(trap) >= 1
        got = await asyncio.wait_for(manager.queue.get(), timeout=5)
        assert got.trap_oid == "1.3.6.1.6.3.1.1.5.3"
        assert {"oid": "1.3.6.1.2.1.2.2.1.1.7", "value": "7"} in got.varbinds  # typed value kept
        # the original source travels as snmpTrapAddress.0
        assert {"oid": snmp_trap.SNMP_TRAP_ADDRESS, "value": "127.0.0.1"} in got.varbinds
    finally:
        relay.close()
        manager.close()


def test_a_stored_trap_is_relayed_to_another_manager_with_its_original_source() -> None:
    asyncio.run(_forward_scenario())
