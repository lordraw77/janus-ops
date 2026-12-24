"""The syslog receiver: RFC 3164 and RFC 5424 over UDP and TCP into `syslog_message`.

As for SNMP traps, only what can be attributed is kept: a message is stored when its source
address is the address of an inventory node (a node addressed by name is resolved). Anything
else is dropped and only counted. Syslog has no authentication: this protects the database from
strangers, not from someone who can spoof a node's address on the network.

Messages are kept for the days set in the console (Settings, `syslog_settings`), or
JANUS_SYSLOG_KEEP_DAYS when none is set there.

Each source is limited to JANUS_SYSLOG_RATE_PER_MIN messages a minute. The time of a message
is when it arrived: device clocks are often wrong. TCP accepts both framings of RFC 6587
(octet counting and one message per line).

It runs as a process of its own (compose profile syslog).
"""

import asyncio
import contextlib
import ipaddress
import logging
import re
import socket
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_ops import heartbeat

log = logging.getLogger(__name__)

HEARTBEAT = "syslog-receiver"
MAX_MESSAGE = 8192
QUEUE_MAX = 20_000
BATCH = 1000
NODES_REFRESH_S = 30
RESOLVE_TIMEOUT_S = 3.0
MAX_CONNECTIONS = 512
MAX_PER_SOURCE = 16

_PRI = re.compile(r"<(\d{1,3})>")
_RFC5424 = re.compile(r"1 (?:\S+) (?:\S+) (?P<app>\S+) (?:\S+) (?:\S+) (?P<rest>.*)", re.DOTALL)
_SD = re.compile(r'(?:-|(?:\[(?:[^\]"\\]|\\.|"(?:[^"\\]|\\.)*")*\])+) ?')
# "Dec  3 10:00:00 host " or "2026-12-03T10:00:00Z host " (ESXi and others, without the version)
_HEADER = re.compile(
    r"(?:[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d|\d{4}-\d\d-\d\dT\d\d:\d\d:\S+) +(?:\S+ +)?"
)
_TAG = re.compile(r"(?P<app>[^\s:\[\]]{1,48})(?:\[\d+\])?: ?")


@dataclass(frozen=True)
class Message:
    facility: int
    severity: int
    app: str | None
    message: str


def parse(data: bytes) -> Message | None:
    """None for an empty datagram. What has no recognisable header is kept as it is."""
    line = data[:MAX_MESSAGE].decode("utf-8", errors="replace")
    line = line.replace("\x00", "").strip("\r\n \ufeff")
    if not line:
        return None
    facility, severity = 1, 5  # user.notice, the default of RFC 3164
    pri = _PRI.match(line)
    if pri and int(pri[1]) <= 191:
        facility, severity = divmod(int(pri[1]), 8)
        line = line[pri.end() :]
    app = None
    if modern := _RFC5424.match(line):
        app = None if modern["app"] == "-" else modern["app"][:48]
        rest = modern["rest"]
        sd = _SD.match(rest)
        line = (rest[sd.end() :] if sd else rest).lstrip("\ufeff")
    else:
        if header := _HEADER.match(line):
            line = line[header.end() :]
        if tag := _TAG.match(line):
            app, line = tag["app"], line[tag.end() :]
    return Message(facility, severity, app, line)


def split_frames(buffer: bytearray) -> list[bytes]:
    """Takes the complete messages out of a TCP buffer. ValueError when a frame is too long."""
    frames: list[bytes] = []
    while buffer:
        counted = re.match(rb"([1-9]\d{0,5}) <", buffer)
        if counted:  # octet counting: "<length> <message>"
            size, start = int(counted[1]), len(counted[1]) + 1
            if size > MAX_MESSAGE * 2:
                raise ValueError("frame too long")
            if len(buffer) < start + size:
                break
            frames.append(bytes(buffer[start : start + size]))
            del buffer[: start + size]
            continue
        end = buffer.find(b"\n")
        if end < 0:
            if len(buffer) > MAX_MESSAGE * 2:
                raise ValueError("line too long")
            break
        frames.append(bytes(buffer[:end]))
        del buffer[: end + 1]
    return frames


def normalise(address: str) -> str | None:
    """One spelling per address (IPv4-mapped IPv6 as IPv4), or None for a name."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return None
    return str(getattr(ip, "ipv4_mapped", None) or ip)


class RateLimit:
    """At most `limit` messages per source in each minute."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._window = 0
        self._count: dict[str, int] = {}

    def allow(self, source: str, now: float | None = None) -> bool:
        window = int((time.monotonic() if now is None else now) // 60)
        if window != self._window:
            self._window, self._count = window, {}
        self._count[source] = self._count.get(source, 0) + 1
        return self._count[source] <= self.limit


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, receiver: "Receiver") -> None:
        self.receiver = receiver

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        self.receiver.accept(str(addr[0]), data)


class Receiver:
    def __init__(
        self, db: AsyncEngine, host: str, port: int, keep_days: int, rate_per_min: int
    ) -> None:
        self.db, self.host, self.port = db, host, port
        self.keep_days = self.default_keep_days = keep_days
        self.limit = RateLimit(rate_per_min)
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(QUEUE_MAX)
        self.nodes: dict[str, str] = {}  # address -> node id
        self.received = 0
        self.dropped = 0
        self._last_log = 0.0
        self._connections: dict[str, int] = {}
        self._udp: asyncio.DatagramTransport | None = None
        self._tcp: asyncio.Server | None = None

    def _drop(self, why: str, source: str, count: int = 1) -> None:
        self.dropped += count
        if time.monotonic() - self._last_log > 60:
            self._last_log = time.monotonic()
            log.warning(
                "syslog message dropped (%s) from %s; %d dropped so far", why, source, self.dropped
            )

    def accept(self, address: str, data: bytes) -> None:
        source = normalise(address) or address
        node_id = self.nodes.get(source)
        if node_id is None:
            self._drop("source is not an inventory node", source)
            return
        if not self.limit.allow(source):
            self._drop("rate limit", source)
            return
        msg = parse(data)
        if msg is None:
            return
        try:
            self.queue.put_nowait(
                {
                    "n": node_id,
                    "ip": source,
                    "f": msg.facility,
                    "s": msg.severity,
                    "a": msg.app,
                    "m": msg.message,
                }
            )
        except asyncio.QueueFull:
            self._drop("queue full", source)

    async def load_nodes(self) -> None:
        async with self.db.connect() as conn:
            rows = (await conn.execute(text("SELECT id, address FROM node ORDER BY name"))).all()
        loop = asyncio.get_running_loop()

        async def addresses(address: str) -> list[str]:
            if ip := normalise(address):
                return [ip]
            try:
                found = await asyncio.wait_for(
                    loop.getaddrinfo(address, None, type=socket.SOCK_DGRAM), RESOLVE_TIMEOUT_S
                )
            except (OSError, TimeoutError, UnicodeError):
                return []
            return [ip for item in found if (ip := normalise(str(item[4][0])))]

        nodes: dict[str, str] = {}
        for row, found in zip(
            rows, await asyncio.gather(*(addresses(r.address) for r in rows)), strict=True
        ):
            for ip in found:
                nodes.setdefault(ip, str(row.id))
        self.nodes = nodes

    async def flush(self) -> int:
        """Stores up to BATCH queued messages; returns how many."""
        batch: list[dict[str, Any]] = []
        while len(batch) < BATCH and not self.queue.empty():
            batch.append(self.queue.get_nowait())
        if not batch:
            return 0
        try:
            async with self.db.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO syslog_message"
                        " (node_id, source_ip, facility, severity, app, message)"
                        " VALUES (CAST(:n AS uuid), :ip, :f, :s, :a, :m)"
                    ),
                    batch,
                )
        except Exception:
            self._drop("database error", batch[0]["ip"], len(batch))
            raise
        self.received += len(batch)
        return len(batch)

    async def load_keep_days(self) -> bool:
        """The value of the console wins over the environment. True when it changed."""
        async with self.db.connect() as conn:
            chosen = await conn.scalar(text("SELECT keep_days FROM syslog_settings"))
        previous, self.keep_days = self.keep_days, chosen or self.default_keep_days
        return previous != self.keep_days

    async def prune(self) -> None:
        async with self.db.begin() as conn:
            await conn.execute(
                text(
                    "SELECT drop_chunks('syslog_message', older_than => make_interval(days => :d))"
                ),
                {"d": self.keep_days},
            )

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        address = str(writer.get_extra_info("peername")[0])
        source = normalise(address) or address
        open_here = self._connections.get(source, 0)
        if (
            source not in self.nodes
            or open_here >= MAX_PER_SOURCE
            or sum(self._connections.values()) >= MAX_CONNECTIONS
        ):
            self._drop("connection refused", source)
            writer.close()
            return
        self._connections[source] = open_here + 1
        buffer = bytearray()
        try:
            while chunk := await reader.read(65536):
                buffer.extend(chunk)
                for frame in split_frames(buffer):
                    self.accept(source, frame)
                await asyncio.sleep(0)  # a fast sender must not starve the writer
            if buffer:  # the last line without a newline
                self.accept(source, bytes(buffer))
        except ValueError as exc:
            self._drop(str(exc), source)
        except OSError:
            pass
        finally:
            self._connections[source] -= 1
            if not self._connections[source]:
                del self._connections[source]
            writer.close()

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        await self.load_nodes()
        await self.load_keep_days()
        self._udp, _ = await loop.create_datagram_endpoint(
            lambda: _Udp(self), local_addr=(self.host, self.port)
        )
        with contextlib.suppress(OSError):  # room for bursts
            self._udp.get_extra_info("socket").setsockopt(
                socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024
            )
        self._tcp = await asyncio.start_server(self._client, self.host, self.port)
        log.info("syslog receiver listening on %s:%d (udp and tcp)", self.host, self.port)

    def close(self) -> None:
        if self._udp is not None:
            self._udp.close()
        if self._tcp is not None:
            self._tcp.close()

    async def run(self) -> None:
        await self.open()
        beating = asyncio.create_task(
            heartbeat.keep_beating(
                self.db,
                HEARTBEAT,
                lambda: {
                    "port": self.port,
                    "dropped": self.dropped,
                    "received": self.received,
                    "default_keep_days": self.default_keep_days,
                },
            )
        )
        refreshed = time.monotonic()
        pruned = 0.0
        try:
            while True:
                try:
                    stored = await self.flush()
                    if time.monotonic() - refreshed > NODES_REFRESH_S:
                        refreshed = time.monotonic()
                        await self.load_nodes()
                        if await self.load_keep_days():
                            pruned = 0.0  # apply the new value now
                    if time.monotonic() - pruned > 3600:
                        pruned = time.monotonic()
                        await self.prune()
                except Exception:
                    log.exception("syslog storage failed")
                    stored = 0
                if stored < BATCH:
                    await asyncio.sleep(0.5)
        finally:
            beating.cancel()
            self.close()


async def run_standalone(settings: Any) -> int:
    from janus_ops.db import create_engine

    if not settings.syslog_port:
        log.error("JANUS_SYSLOG_PORT must be set")
        return 2
    db = create_engine(settings)
    try:
        await Receiver(
            db,
            settings.syslog_bind,
            settings.syslog_port,
            settings.syslog_keep_days,
            settings.syslog_rate_per_min,
        ).run()
    except OSError as exc:
        log.error("syslog receiver cannot listen on port %d: %s", settings.syslog_port, exc)
    finally:
        await db.dispose()
    return 1
