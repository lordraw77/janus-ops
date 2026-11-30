"""The SNMP trap receiver (F8, FR-82): v1/v2c and SNMPv3 notifications into the `snmp_trap` table.

Only what can be attributed is kept. A trap is stored when

- its community is one of `JANUS_SNMP_TRAP_COMMUNITIES`, or it is an SNMPv3 trap of a user in
  `JANUS_SNMP_TRAP_V3_USERS` (authenticated, and encrypted when the user has a privacy key), and
- its source address is the address of an inventory node. The node needs no SNMP capability or
  credential: those are for polling, a trap only has to be attributable.

Anything else is dropped and only counted (a log line each minute at most), so a scan or a
spoofed flood cannot fill the database. A source is also limited to RATE_PER_MIN traps a minute.
An SNMPv3 trap is sent with the *sender's* engine id, so each v3 user is configured with the
engine id of the device that sends as that user (a JSON list, see `parse_v3_users`); a trap with
another engine id, user or key is dropped by the protocol layer. noAuthNoPriv is not accepted.

pysnmp delivers a trap in a synchronous callback: it only queues it, and a task writes to the
database (so a slow database never blocks the socket).
"""

import asyncio
import contextlib
import ipaddress
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from pyasn1.type import univ
from pysnmp.carrier.asyncio.dgram import udp
from pysnmp.entity import config, engine
from pysnmp.entity.rfc3413 import ntfrcv
from pysnmp.proto.rfc1902 import IpAddress, OctetString
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_ops import heartbeat
from janus_ops.monitoring.snmp_poll import AUTH, PRIV

log = logging.getLogger(__name__)

SNMP_TRAP_OID = "1.3.6.1.6.3.1.1.4.1.0"
RATE_PER_MIN = 120
QUEUE_MAX = 1000
KEEP_DAYS = 30
HEARTBEAT = "snmp-trap-receiver"
VALUE_CHARS = 500
MAX_VARBINDS = 40


@dataclass(frozen=True)
class Trap:
    source_ip: str
    trap_oid: str | None
    varbinds: list[dict[str, str]]
    version: str = "v2c"  # v1, v2c or v3: how it arrived
    # the typed values as received, for forwarding (the text above is lossy)
    raw: tuple[tuple[str, Any], ...] = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class Forward:
    host: str
    port: int
    community: str


SNMP_TRAP_ADDRESS = "1.3.6.1.6.3.18.1.3.0"
FORWARD_TIMEOUT_S = 3.0
MAX_FORWARDS = 8


def parse_forwards(raw: str | None, own_port: int = 0) -> list[Forward]:
    """`[{"host": "nms.example", "port": 162, "community": "..."}]`: where stored traps are
    relayed (SNMPv2c). ValueError, never with a community in the message, when an entry is wrong;
    a target that is this receiver itself would loop and is refused."""
    if not raw or not raw.strip():
        return []
    try:
        entries = json.loads(raw)
    except ValueError:
        raise ValueError("JANUS_SNMP_TRAP_FORWARD is not valid JSON") from None
    if not isinstance(entries, list) or len(entries) > MAX_FORWARDS:
        raise ValueError(f"JANUS_SNMP_TRAP_FORWARD must be a list of at most {MAX_FORWARDS}")
    out: list[Forward] = []
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            raise ValueError(f"trap forward {n}: not an object")
        host, community = str(e.get("host", "")).strip(), e.get("community")
        port = e.get("port", 162)
        if not 1 <= len(host) <= 253 or any(c.isspace() for c in host):
            raise ValueError(f"trap forward {n}: host is missing or invalid")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError(f"trap forward {n}: port must be 1-65535")
        if not isinstance(community, str) or not 1 <= len(community) <= 64:
            raise ValueError(f"trap forward {n}: community must be 1-64 characters")
        if own_port and port == own_port and host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
            raise ValueError(f"trap forward {n}: it points at this receiver (a loop)")
        out.append(Forward(host, port, community))
    return out


@dataclass(frozen=True)
class V3User:
    user: str
    engine_id: str  # hex: the engine id of the device that sends as this user
    auth_protocol: str
    auth: str
    priv_protocol: str | None = None
    priv: str | None = None


_HEX = set("0123456789abcdefABCDEF")
MODEL_VERSION = {1: "v1", 2: "v2c", 3: "v3"}


def parse_v3_users(raw: str | None) -> list[V3User]:
    """`[{"user": "ups", "engine_id": "80001f8880...", "auth_protocol": "SHA256", "auth": "...",
    "priv_protocol": "AES128", "priv": "..."}]`. Raises ValueError (never with a passphrase in the
    message) when an entry is wrong, so a typo stops the receiver instead of ignoring it."""
    if not raw or not raw.strip():
        return []
    try:
        entries = json.loads(raw)
    except ValueError:
        raise ValueError("JANUS_SNMP_TRAP_V3_USERS is not valid JSON") from None
    if not isinstance(entries, list):
        raise ValueError("JANUS_SNMP_TRAP_V3_USERS must be a list")
    users: list[V3User] = []
    seen: set[tuple[str, str]] = set()
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            raise ValueError(f"v3 trap user {n}: not an object")
        name, engine_id = str(e.get("user", "")), str(e.get("engine_id", "")).removeprefix("0x")
        auth_protocol = str(e.get("auth_protocol", "SHA256"))
        auth, priv = e.get("auth"), e.get("priv")
        priv_protocol = str(e.get("priv_protocol", "AES128")) if priv else None
        if not 1 <= len(name) <= 32:
            raise ValueError(f"v3 trap user {n}: user must be 1-32 characters")
        if not (10 <= len(engine_id) <= 64 and len(engine_id) % 2 == 0 and set(engine_id) <= _HEX):
            raise ValueError(f"v3 trap user {n}: engine_id must be 5-32 bytes in hex")
        if auth_protocol not in AUTH:
            raise ValueError(f"v3 trap user {n}: auth_protocol must be one of {sorted(AUTH)}")
        if not isinstance(auth, str) or len(auth) < 8:
            raise ValueError(f"v3 trap user {n}: auth passphrase needs at least 8 characters")
        if priv is not None and (not isinstance(priv, str) or len(priv) < 8):
            raise ValueError(f"v3 trap user {n}: priv passphrase needs at least 8 characters")
        if priv_protocol is not None and priv_protocol not in PRIV:
            raise ValueError(f"v3 trap user {n}: priv_protocol must be one of {sorted(PRIV)}")
        key = (name, engine_id.lower())
        if key in seen:
            raise ValueError(f"v3 trap user {n}: duplicate user and engine_id")
        seen.add(key)
        users.append(
            V3User(name, engine_id.lower(), auth_protocol, auth, priv_protocol, priv or None)
        )
    return users


def _value(raw: Any) -> str:
    """A varbind value as text; byte strings that are not printable come out as hex."""
    try:
        if isinstance(raw, IpAddress):
            return str(raw.prettyPrint())[:VALUE_CHARS]  # dotted, not hex
        if isinstance(raw, univ.OctetString):
            octets = bytes(raw.asOctets())  # type: ignore[no-untyped-call]
            if all(32 <= b < 127 or b in (9, 10, 13) for b in octets):
                return octets.decode("ascii")[:VALUE_CHARS]
            return "0x" + octets.hex()[:VALUE_CHARS]
        return str(raw.prettyPrint())[:VALUE_CHARS]
    except Exception:  # noqa: BLE001 - an odd value must not lose the trap
        return str(raw)[:VALUE_CHARS]


def to_trap(source_ip: str, var_binds: list[tuple[Any, Any]], version: str = "v2c") -> Trap:
    """The varbinds of a v2c notification: sysUpTime.0, snmpTrapOID.0, then the payload."""
    rows: list[dict[str, str]] = []
    typed: list[tuple[str, Any]] = []
    trap_oid: str | None = None
    for name, raw in var_binds[:MAX_VARBINDS]:
        oid = ".".join(str(part) for part in name)
        typed.append((oid, raw))
        value = _value(raw)
        if oid == SNMP_TRAP_OID:
            trap_oid = value.lstrip(".")
        rows.append({"oid": oid, "value": value})
    return Trap(source_ip, trap_oid, rows, version, tuple(typed))


class RateLimit:
    """At most `limit` events per source in the last minute."""

    def __init__(self, limit: int = RATE_PER_MIN) -> None:
        self.limit = limit
        self._seen: dict[str, list[float]] = {}

    def allow(self, source: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        window = [t for t in self._seen.get(source, []) if now - t < 60]
        if len(window) >= self.limit:
            self._seen[source] = window
            return False
        window.append(now)
        self._seen[source] = window
        if len(self._seen) > 4096:  # sources come and go
            for key in [k for k, v in self._seen.items() if not v or now - v[-1] >= 60]:
                del self._seen[key]
        return True


def same_address(a: str, b: str) -> bool:
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return False


async def _node_for(db: AsyncEngine, source_ip: str) -> str | None:
    """The inventory node at this address (names are not resolved: a trap is matched on the
    address the inventory holds)."""
    async with db.connect() as conn:
        rows = await conn.execute(text("SELECT id, address FROM node"))
        for row in rows:
            if same_address(row.address, source_ip):
                return str(row.id)
    return None


class Receiver:
    def __init__(
        self,
        db: AsyncEngine,
        communities: list[str],
        host: str,
        port: int,
        v3_users: list[V3User] | None = None,
        forwards: list[Forward] | None = None,
    ) -> None:
        self.forwards = forwards or []
        self.forwarded = 0
        self._fwd_engine: Any = None
        self.db, self.communities, self.host, self.port = db, communities, host, port
        self.v3_users = v3_users or []
        self._model = 2  # security model of the message being delivered (set by the observer)
        self.queue: asyncio.Queue[Trap] = asyncio.Queue(QUEUE_MAX)
        self.limit = RateLimit()
        self.dropped = 0
        self._last_log = 0.0
        self._engine: Any = None

    def _on_notification(self, snmp_engine: Any, state_ref: Any, *args: Any) -> None:
        var_binds = args[2]
        try:
            _, address = snmp_engine.message_dispatcher.get_transport_info(state_ref)
            source = str(address[0])
        except Exception:  # noqa: BLE001
            return
        if not self.limit.allow(source):
            self._drop("rate limit", source)
            return
        version = MODEL_VERSION.get(self._model, "v2c")
        try:
            self.queue.put_nowait(to_trap(source, [(n, v) for n, v in var_binds], version))
        except asyncio.QueueFull:
            self._drop("queue full", source)

    def _observe(
        self, snmp_engine: Any, execpoint: str, variables: dict[str, Any], ctx: Any
    ) -> None:
        # runs just before the notification callback for the same message (one thread)
        with contextlib.suppress(Exception):
            self._model = int(variables["securityModel"])

    def _drop(self, why: str, source: str) -> None:
        self.dropped += 1
        if time.monotonic() - self._last_log > 60:
            self._last_log = time.monotonic()
            log.warning(
                "snmp trap dropped (%s) from %s; %d dropped so far", why, source, self.dropped
            )

    def open(self) -> None:
        eng = engine.SnmpEngine()
        config.add_transport(
            eng, udp.DOMAIN_NAME, udp.UdpTransport().open_server_mode((self.host, self.port))
        )
        for n, community in enumerate(self.communities):
            # one security name per community; the index is the name, the secret never is
            config.add_v1_system(eng, f"janus-trap-{n}", community)
        for u in self.v3_users:
            kwargs: dict[str, Any] = {
                "authProtocol": AUTH[u.auth_protocol],
                "authKey": u.auth,
                "securityEngineId": OctetString(hexValue=u.engine_id),
            }
            if u.priv and u.priv_protocol:
                kwargs.update(privProtocol=PRIV[u.priv_protocol], privKey=u.priv)
            config.add_v3_user(eng, u.user, **kwargs)
        eng.observer.register_observer(self._observe, "rfc3412.receiveMessage:request")
        ntfrcv.NotificationReceiver(eng, self._on_notification)
        eng.open_dispatcher()
        self._engine = eng
        log.info(
            "snmp trap receiver listening on %s:%d/udp (%d communities, %d v3 users)",
            self.host,
            self.port,
            len(self.communities),
            len(self.v3_users),
        )

    def close(self) -> None:
        if self._fwd_engine is not None:
            with contextlib.suppress(Exception):
                self._fwd_engine.close_dispatcher()
            self._fwd_engine = None
        if self._engine is not None:
            self._engine.close_dispatcher()
            self._engine = None

    async def store(self, trap: Trap) -> bool:
        node_id = await _node_for(self.db, trap.source_ip)
        if node_id is None:
            self._drop("source is not an inventory node", trap.source_ip)
            return False
        async with self.db.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO snmp_trap (node_id, source_ip, version, trap_oid, varbinds)"
                    " VALUES (CAST(:n AS uuid), :ip, :ver, :oid, CAST(:vb AS jsonb))"
                ),
                {
                    "n": node_id,
                    "ip": trap.source_ip,
                    "ver": trap.version,
                    "oid": trap.trap_oid,
                    "vb": json.dumps(trap.varbinds),
                },
            )
        return True

    async def forward(self, trap: Trap) -> int:
        """Relays a stored trap to every target as an SNMPv2c trap (RFC 3584 proxy style: the
        payload as received plus `snmpTrapAddress.0` with the original source, since the manager
        sees this receiver as the sender). A target that fails is logged and skipped. Returns
        how many targets were sent to."""
        if not self.forwards or not trap.trap_oid:
            return 0
        from pysnmp.hlapi.v3arch.asyncio import (
            CommunityData,
            ContextData,
            NotificationType,
            ObjectIdentity,
            ObjectType,
            SnmpEngine,
            UdpTransportTarget,
            send_notification,
        )
        from pysnmp.proto.rfc1902 import IpAddress

        if self._fwd_engine is None:
            self._fwd_engine = SnmpEngine()
        payload = [
            ObjectType(ObjectIdentity(oid), value)
            for oid, value in trap.raw
            if oid not in ("1.3.6.1.2.1.1.3.0", SNMP_TRAP_OID)
        ]
        with contextlib.suppress(Exception):  # an IPv6 source has no snmpTrapAddress form
            payload.append(ObjectType(ObjectIdentity(SNMP_TRAP_ADDRESS), IpAddress(trap.source_ip)))
        sent = 0
        for f in self.forwards:
            try:
                target = await UdpTransportTarget.create(
                    (f.host, f.port), timeout=FORWARD_TIMEOUT_S, retries=0
                )
                note = NotificationType(ObjectIdentity(trap.trap_oid)).add_varbinds(*payload)
                indication, *_ = await send_notification(
                    self._fwd_engine,
                    CommunityData(f.community),
                    target,
                    ContextData(),
                    "trap",
                    note,
                )
                if indication:
                    raise OSError(str(indication))
                sent += 1
            except Exception as exc:  # noqa: BLE001 - a dead manager must not stop the others
                log.warning(
                    "snmp trap forward to %s:%d failed: %s", f.host, f.port, type(exc).__name__
                )
        self.forwarded += sent
        return sent

    async def prune(self) -> None:
        async with self.db.begin() as conn:
            await conn.execute(
                text("DELETE FROM snmp_trap WHERE received_at < now() - make_interval(days => :d)"),
                {"d": KEEP_DAYS},
            )

    async def run(self) -> None:
        """Open the socket, then store traps until cancelled."""
        try:
            self.open()
        except OSError as exc:
            log.error("snmp trap receiver cannot listen on %s:%d: %s", self.host, self.port, exc)
            return
        pruned = 0.0
        beating = asyncio.create_task(
            heartbeat.keep_beating(
                self.db,
                HEARTBEAT,
                lambda: {
                    "port": self.port,
                    "dropped": self.dropped,
                    "forwarded": self.forwarded,
                },
            )
        )
        try:
            while True:
                try:
                    trap = await asyncio.wait_for(self.queue.get(), timeout=60)
                except TimeoutError:
                    trap = None
                try:
                    if trap is not None and await self.store(trap):
                        await self.forward(trap)
                    if time.monotonic() - pruned > 3600:
                        pruned = time.monotonic()
                        await self.prune()
                except Exception:
                    log.exception("snmp trap storage failed")
        finally:
            beating.cancel()
            self.close()


async def run_standalone(settings: Any) -> int:
    """The receiver as a process of its own (compose profile snmp-traps)."""
    from janus_ops.db import create_engine

    communities = parse_communities(
        settings.snmp_trap_communities.get_secret_value()
        if settings.snmp_trap_communities
        else None
    )
    try:
        v3_users = parse_v3_users(
            settings.snmp_trap_v3_users.get_secret_value() if settings.snmp_trap_v3_users else None
        )
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    try:
        forwards = parse_forwards(
            settings.snmp_trap_forward.get_secret_value() if settings.snmp_trap_forward else None,
            settings.snmp_trap_port,
        )
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    if not settings.snmp_trap_port or not (communities or v3_users):
        log.error(
            "JANUS_SNMP_TRAP_PORT and JANUS_SNMP_TRAP_COMMUNITIES or JANUS_SNMP_TRAP_V3_USERS"
            " must be set"
        )
        return 2
    db = create_engine(settings)
    try:
        await Receiver(
            db, communities, settings.snmp_trap_bind, settings.snmp_trap_port, v3_users, forwards
        ).run()
    finally:
        await db.dispose()
    return 1  # run() returns only when the socket could not be opened


def parse_communities(raw: str | None) -> list[str]:
    return [c.strip() for c in (raw or "").split(",") if c.strip()]
