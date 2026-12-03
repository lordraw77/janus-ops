"""Check kinds, their parameters and how one evaluation turns into a raw state.

Kinds:
- host:    the node's agent is connected (Agent connectivity)
- metric:  a telemetry series compared with warn/crit thresholds (worst matching series wins)
- systemd: no failed unit (any, or one named unit), from the agent's facts
- port:    something listens on a port, from the agent's facts
- tcp:     the server can open a TCP connection to the node (no agent needed); latency thresholds
- http:    the server gets an expected HTTP status (no agent needed); latency thresholds
- backup:  the Proxmox cluster behind the node has no guest without a recent backup (FR-53):
           failed or missing = CRIT, stale or not in any job = WARN. Needs the PVE access.
- process: at least N processes with a given name (or command line) run on the node, from
           `pgrep` through the agent (exec allowed on the node, Linux).
- logs:    the journal of a systemd unit (last minutes) or the tail of a file under /var/log has
           no lines with error words, through the agent (exec allowed on the node, Linux).
- probe:   one named measurement of a service (PostgreSQL, Apache status, Proxmox, Docker), read by
           a connector in the server (monitoring/probes); the number is graded by the thresholds.
- forecast: when a telemetry series (a file system's use, say) reaches a limit, by a straight line
           fitted to the last hours or days of the agent's samples. The value is the days left
           (capped at 3650); warn/crit are "fewer days than". Configurable: the series, the window
           the line is fitted to, and the limit. Needs the agent's telemetry (kept 30 days).
- snmp:    one numeric OID read by SNMP GET from the server (FR-82, no agent needed); the
           value times `scale` is compared with the thresholds. Needs the node's SNMP capability.
"""

import asyncio
import contextlib
import json
import re
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from janus_ops.agents.ingest import LABEL_KEY, NAME
from janus_ops.monitoring import probes
from janus_ops.monitoring.snmp_poll import Reading
from janus_ops.proxmox.access import ProxmoxAccess
from janus_ops.proxmox.backup_audit import collect as collect_backups
from janus_ops.proxmox.client import PveError

State = Literal["ok", "warn", "crit", "unknown"]
Kind = Literal[
    "host",
    "metric",
    "systemd",
    "service",
    "port",
    "tcp",
    "http",
    "backup",
    "snmp",
    "fritzbox",
    "probe",
    "process",
    "logs",
    "forecast",
]
FACTS_STALE = timedelta(minutes=3)
METRIC_STALE = timedelta(minutes=5)
MAX_OUTPUT = 1000


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HostParams(_Params):
    pass


class MetricParams(_Params):
    metric: str = Field(pattern=NAME.pattern)
    labels: dict[str, str] = Field(default_factory=dict, max_length=4)
    # 0 = latest value; otherwise the average over this many seconds
    window_s: int = Field(default=0, ge=0, le=3600)

    @field_validator("labels")
    @classmethod
    def _labels(cls, value: dict[str, str]) -> dict[str, str]:
        for k, v in value.items():
            if not LABEL_KEY.match(k) or len(v) > 128:
                raise ValueError("invalid label")
        return value


FORECAST_MIN_POINTS = 10
FORECAST_CAP_DAYS = 3650.0


class ForecastParams(_Params):
    metric: str = Field(pattern=NAME.pattern)
    labels: dict[str, str] = Field(default_factory=dict, max_length=4)
    # how much history the line is fitted to: short reacts to a sudden growth, long smooths it
    window_h: int = Field(default=72, ge=2, le=720)
    # the value that counts as "full" (100 for a percentage)
    limit: float = Field(default=100.0, gt=0, le=1e15)

    @field_validator("labels")
    @classmethod
    def _labels(cls, value: dict[str, str]) -> dict[str, str]:
        for k, v in value.items():
            if not LABEL_KEY.match(k) or len(v) > 128:
                raise ValueError("invalid label")
        return value


class SystemdParams(_Params):
    unit: str | None = Field(default=None, pattern=r"^[A-Za-z0-9@:._\\-]{1,256}$")


class ServiceParams(_Params):
    # one unit, checked with `systemctl is-active`: the command is fixed, only the name varies
    unit: str = Field(pattern=r"^[A-Za-z0-9@:._\\-]{1,256}$")


class PortParams(_Params):
    port: int = Field(ge=1, le=65535)
    proto: Literal["tcp", "udp"] = "tcp"


class TcpParams(_Params):
    port: int = Field(ge=1, le=65535)
    host: str | None = Field(default=None, max_length=253)
    timeout_s: float = Field(default=5, gt=0, le=30)


PROCESS_NAME = re.compile(
    r"^[A-Za-z0-9._@+][A-Za-z0-9._@+-]{0,14}$"
)  # the kernel keeps 15 characters
PROCESS_CMDLINE = re.compile(r"^[A-Za-z0-9._/:@=+][A-Za-z0-9 ._/:@=+-]{0,99}$")
LOG_UNIT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@:._-]{0,255}$")
LOG_PATH = re.compile(r"^/var/log/[A-Za-z0-9._@+/-]{1,200}$")
LOG_WORDS = ["error", "fatal", "exception", "panic"]


class ProcessParams(_Params):
    match: Literal["name", "cmdline"] = "name"
    # `name`: the exact process name (what `ps -e` shows, 15 characters at most);
    # `cmdline`: text that appears in the command line
    pattern: str = Field(max_length=100)
    min_count: int = Field(default=1, ge=1, le=1000)

    @model_validator(mode="after")
    def _fits(self) -> "ProcessParams":
        rule = PROCESS_NAME if self.match == "name" else PROCESS_CMDLINE
        if not rule.match(self.pattern) or self.pattern != self.pattern.strip():
            raise ValueError("invalid process pattern")
        return self


class LogsParams(_Params):
    source: Literal["unit", "file"]
    unit: str | None = Field(default=None, max_length=256)  # source unit: the journal of a unit
    path: str | None = Field(default=None, max_length=256)  # source file: under /var/log
    # a line counts when it contains one of these words, whatever the case
    words: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(
        default_factory=lambda: list(LOG_WORDS), min_length=1, max_length=8
    )
    since_min: int = Field(default=15, ge=1, le=1440)  # unit: how far back to read
    last_lines: int = Field(default=200, ge=10, le=2000)  # file: how many lines from the end

    @model_validator(mode="after")
    def _fits(self) -> "LogsParams":
        if self.source == "unit":
            if not self.unit or not LOG_UNIT.match(self.unit) or self.path:
                raise ValueError("a unit name is needed")
        elif not self.path or ".." in self.path or not LOG_PATH.match(self.path) or self.unit:
            raise ValueError("a path under /var/log is needed")
        if any(not w.strip() or any(ord(c) < 32 for c in w) for w in self.words):
            raise ValueError("invalid words")
        return self


def process_argv(p: ProcessParams) -> list[str]:
    """`pgrep -c`: prints how many processes match. No shell: the pattern is one argument."""
    if p.match == "name":
        return ["pgrep", "-c", "-x", "--", p.pattern]
    escaped = re.sub(r"([.\[\](){}*+?|^$\\])", r"\\\1", p.pattern)
    return ["pgrep", "-c", "-f", "--", escaped]


def logs_argv(p: LogsParams) -> list[str]:
    if p.source == "unit":
        return [
            "journalctl", "-u", str(p.unit), "--since", f"{p.since_min} min ago",
            "--no-pager", "-q", "-o", "cat",
        ]  # fmt: skip
    return ["tail", "-n", str(p.last_lines), "--", str(p.path)]


class HttpParams(_Params):
    url: str = Field(max_length=2048, pattern=r"^https?://\S+$")
    expect_status: str = Field(default="200-399", pattern=r"^\d{3}(-\d{3})?(,\d{3}(-\d{3})?)*$")
    contains: str | None = Field(default=None, max_length=256)
    verify_tls: bool = True
    timeout_s: float = Field(default=10, gt=0, le=60)


class SnmpParams(_Params):
    # numeric OID only: no MIB files are loaded, so the check cannot depend on them
    oid: str = Field(pattern=r"^[0-2](\.\d{1,10}){1,63}$", max_length=256)
    # multiplies the raw value before the thresholds, e.g. 0.1 for tenths of a degree
    scale: float = Field(default=1.0, gt=0, le=1_000_000)
    timeout_s: float = Field(default=5, gt=0, le=30)


class FritzParams(_Params):
    # one item of the FRITZ!Box reading (see monitoring/fritz.py: ITEMS)
    item: Literal["wan_link", "wan_connection", "uptime", "traffic"]


class ProbeParams(_Params):
    # a name of the probe catalog (monitoring/probes): `postgres.connections_used_pct`
    probe: str = Field(max_length=64)
    # the probe's arguments (its catalog entry says which): the URL of an Apache status page…
    args: dict[str, str | bool] = Field(default_factory=dict, max_length=4)
    timeout_s: float = Field(default=10, gt=0, le=60)

    @field_validator("args", mode="before")
    @classmethod
    def _numbers(cls, value: Any) -> Any:
        # a macro that is exactly a number keeps its type (`{$VMID}` -> 100): the argument is text
        if isinstance(value, dict):
            return {
                k: str(v) if isinstance(v, int | float) and not isinstance(v, bool) else v
                for k, v in value.items()
            }
        return value

    @model_validator(mode="after")
    def _known(self) -> "ProbeParams":
        probe = probes.CATALOG.get(self.probe)
        if probe is None:
            raise ValueError("unknown probe")
        unknown = set(self.args) - set(probe.args)
        if unknown:
            raise ValueError(f"the probe has no argument {sorted(unknown)[0]}")
        for name, required in probe.args.items():
            if required and not self.args.get(name):
                raise ValueError(f"the probe needs {name}")
        url = self.args.get("url")
        if url is not None and not re.fullmatch(r"https?://\S{1,2000}", str(url)):
            raise ValueError("url must be http or https")
        return self


class BackupParams(_Params):
    # longer than the schedule of the jobs when set; default: each guest's own job period
    max_age_h: int | None = Field(default=None, ge=1, le=24 * 90)
    # guests that are not backed up on purpose: left out of the audit of this check
    ignore_vmids: list[Annotated[int, Field(ge=1, le=999_999_999)]] = Field(
        default_factory=list, max_length=200
    )


PARAMS: dict[str, type[_Params]] = {
    "host": HostParams,
    "metric": MetricParams,
    "systemd": SystemdParams,
    "service": ServiceParams,
    "port": PortParams,
    "tcp": TcpParams,
    "http": HttpParams,
    "backup": BackupParams,
    "snmp": SnmpParams,
    "fritzbox": FritzParams,
    "probe": ProbeParams,
    "process": ProcessParams,
    "logs": LogsParams,
    "forecast": ForecastParams,
}
# kinds whose value can be compared with thresholds
THRESHOLDS = {"metric", "tcp", "http", "snmp", "probe", "logs", "forecast"}
# kinds that need the agent
NEEDS_AGENT = {"host", "metric", "systemd", "port", "forecast"}


@dataclass
class Result:
    state: State
    output: str
    perf: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Check:
    id: str
    node_id: str
    node_name: str
    address: str
    kind: str
    params: dict[str, Any]
    comparison: str | None
    warn: float | None
    crit: float | None


def grade(value: float, comparison: str | None, warn: float | None, crit: float | None) -> State:
    if comparison is None:
        return "ok"

    def over(limit: float | None) -> bool:
        if limit is None:
            return False
        return value > limit if comparison == "gt" else value < limit

    return "crit" if over(crit) else "warn" if over(warn) else "ok"


def _fmt(v: float) -> str:
    return f"{v:.0f}" if abs(v) >= 100 else f"{v:.2f}".rstrip("0").rstrip(".")


async def _metric(conn: AsyncConnection, c: Check) -> Result:
    p = MetricParams.model_validate(c.params)
    if p.window_s:
        sql = (
            "SELECT s.labels, avg(pt.value) AS value FROM metric_series s"
            " JOIN metric_point pt ON pt.series_id = s.id"
            " WHERE s.node_id = :node AND s.name = :name AND s.labels @> CAST(:labels AS jsonb)"
            " AND pt.time > now() - CAST(:window AS interval) GROUP BY s.id, s.labels"
        )
    else:
        sql = (
            "SELECT s.labels, pt.value FROM metric_series s JOIN LATERAL ("
            " SELECT value FROM metric_point WHERE series_id = s.id"
            " AND time > now() - CAST(:window AS interval) ORDER BY time DESC LIMIT 1) pt ON true"
            " WHERE s.node_id = :node AND s.name = :name AND s.labels @> CAST(:labels AS jsonb)"
        )
    window = timedelta(seconds=p.window_s) if p.window_s else METRIC_STALE
    rows = list(
        await conn.execute(
            text(sql),
            {"node": c.node_id, "name": p.metric, "labels": json.dumps(p.labels), "window": window},
        )
    )
    if not rows:
        return Result("unknown", f"No recent data for {p.metric}")
    rank = {"ok": 0, "warn": 1, "crit": 2}
    graded = [
        (grade(r.value, c.comparison, c.warn, c.crit), r.labels, float(r.value)) for r in rows
    ]
    # worst state first, then the most extreme value in the threshold's direction
    sign = -1 if c.comparison == "lt" else 1
    state, labels, value = max(graded, key=lambda g: (rank[g[0]], sign * g[2]))
    where = ", ".join(f"{k}={v}" for k, v in labels.items())
    label = f"{p.metric}{{{where}}}" if where else p.metric
    unit = "%" if p.metric.endswith("_pct") else ""
    limits = ""
    if c.comparison:
        op = ">" if c.comparison == "gt" else "<"
        limits = f" (warn {op} {_fmt(c.warn) if c.warn is not None else '-'},"
        limits += f" crit {op} {_fmt(c.crit) if c.crit is not None else '-'})"
    avg = f" avg {p.window_s}s" if p.window_s else ""
    return Result(state, f"{label}{avg} = {_fmt(value)}{unit}{limits}", {"value": value})


def grade_forecast(c: Check, rows: list[tuple[dict[str, str], float, int, float]]) -> Result:
    """Days until the limit, for each series: (labels, slope per second, points, last value). The
    series that runs out first decides. A line that does not rise never reaches the limit."""
    p = ForecastParams.model_validate(c.params)
    found: list[tuple[float, dict[str, str], float, float]] = []
    for labels, slope, n, last in rows:
        if n < FORECAST_MIN_POINTS or slope is None:
            continue
        per_day = slope * 86400.0
        if last >= p.limit:
            days = 0.0
        elif per_day <= 0:
            days = FORECAST_CAP_DAYS
        else:
            days = min(FORECAST_CAP_DAYS, (p.limit - last) / per_day)
        found.append((days, labels, last, per_day))
    if not found:
        return Result("unknown", f"Not enough history of {p.metric} (need {FORECAST_MIN_POINTS}+)")
    days, labels, last, per_day = min(found, key=lambda f: f[0])
    where = ", ".join(f"{k}={v}" for k, v in labels.items())
    label = f"{p.metric}{{{where}}}" if where else p.metric
    unit = "%" if p.metric.endswith("_pct") else ""
    if days >= FORECAST_CAP_DAYS:
        what = f"{label} = {_fmt(last)}{unit}, not rising: does not reach {_fmt(p.limit)}{unit}"
    elif days <= 0:
        what = f"{label} = {_fmt(last)}{unit}, already at the limit {_fmt(p.limit)}{unit}"
    else:
        what = (
            f"{label} = {_fmt(last)}{unit}, {per_day:+.2f}{unit}/day: "
            f"reaches {_fmt(p.limit)}{unit} in {_fmt(days)} days (line over {p.window_h} h)"
        )
    state = grade(days, c.comparison, c.warn, c.crit)
    if c.comparison:
        what += (
            f" (warn < {_fmt(c.warn) if c.warn is not None else '-'},"
            f" crit < {_fmt(c.crit) if c.crit is not None else '-'} days)"
        )
    return Result(state, what, {"days": days})


_FORECAST = """
SELECT s.labels, g.slope, g.n, l.value AS last FROM metric_series s
JOIN LATERAL (
  SELECT regr_slope(value, extract(epoch FROM time)) AS slope, count(*) AS n
  FROM metric_point WHERE series_id = s.id AND time > now() - CAST(:window AS interval)) g ON true
JOIN LATERAL (
  SELECT value FROM metric_point WHERE series_id = s.id
  AND time > now() - CAST(:stale AS interval) ORDER BY time DESC LIMIT 1) l ON true
WHERE s.node_id = :node AND s.name = :name AND s.labels @> CAST(:labels AS jsonb)
"""


async def _forecast(conn: AsyncConnection, c: Check) -> Result:
    p = ForecastParams.model_validate(c.params)
    rows = await conn.execute(
        text(_FORECAST),
        {
            "node": c.node_id,
            "name": p.metric,
            "labels": json.dumps(p.labels),
            "window": timedelta(hours=p.window_h),
            "stale": METRIC_STALE,
        },
    )
    data = [(dict(r.labels), r.slope, int(r.n), float(r.last)) for r in rows]
    if not data:
        return Result("unknown", f"No recent data for {p.metric}")
    return grade_forecast(c, data)


async def _facts(conn: AsyncConnection, node_id: str) -> dict[str, Any] | None:
    row = (
        await conn.execute(
            text("SELECT facts, facts_at FROM agent WHERE node_id = :id"), {"id": node_id}
        )
    ).first()
    if row is None or row.facts is None or row.facts_at < datetime.now(UTC) - FACTS_STALE:
        return None
    facts: dict[str, Any] = row.facts
    return facts


async def _systemd(conn: AsyncConnection, c: Check) -> Result:
    p = SystemdParams.model_validate(c.params)
    facts = await _facts(conn, c.node_id)
    if facts is None:
        return Result("unknown", "No recent facts from the agent")
    failed: list[str] = facts.get("failed_units", [])
    if p.unit:
        if p.unit in failed:
            return Result("crit", f"{p.unit} failed")
        return Result("ok", f"{p.unit} not failed")
    if failed:
        shown = ", ".join(failed[:10]) + (f" (+{len(failed) - 10})" if len(failed) > 10 else "")
        return Result("crit", f"{len(failed)} failed: {shown}", {"failed": len(failed)})
    return Result("ok", "No failed units", {"failed": 0})


async def _port(conn: AsyncConnection, c: Check) -> Result:
    p = PortParams.model_validate(c.params)
    facts = await _facts(conn, c.node_id)
    if facts is None:
        return Result("unknown", "No recent facts from the agent")
    owners = sorted(
        {
            sock.get("process") or "?"
            for sock in facts.get("listening", [])
            if sock.get("port") == p.port and sock.get("proto") == p.proto
        }
    )
    if owners:
        return Result("ok", f"{p.proto}/{p.port} listening ({', '.join(owners)})")
    return Result("crit", f"Nothing listens on {p.proto}/{p.port}")


async def _tcp(c: Check) -> Result:
    p = TcpParams.model_validate(c.params)
    host = p.host or c.address
    start = time.monotonic()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, p.port), p.timeout_s)
    except TimeoutError:
        return Result("crit", f"{host}:{p.port} timed out after {p.timeout_s:g}s")
    except OSError as exc:
        return Result("crit", f"{host}:{p.port} {exc.strerror or type(exc).__name__}")
    ms = (time.monotonic() - start) * 1000
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    state = grade(ms, c.comparison, c.warn, c.crit)
    return Result(state, f"{host}:{p.port} connected in {ms:.0f} ms", {"latency_ms": ms})


def _status_ok(status: int, spec: str) -> bool:
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        if int(lo) <= status <= int(hi or lo):
            return True
    return False


def _http_get(p: HttpParams) -> tuple[int, bytes, float]:
    ctx = ssl.create_default_context()
    if not p.verify_tls:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    # http(s) only: enforced by HttpParams.url
    req = urllib.request.Request(p.url, headers={"User-Agent": "Janus-Ops check"})  # noqa: S310
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=p.timeout_s, context=ctx) as resp:  # noqa: S310
            body = resp.read(1 << 20)
            status = resp.status
    except urllib.error.HTTPError as exc:
        status, body = exc.code, b""
    return status, body, (time.monotonic() - start) * 1000


async def _http(c: Check) -> Result:
    p = HttpParams.model_validate(c.params)
    try:
        status, body, ms = await asyncio.to_thread(_http_get, p)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        return Result("crit", f"{p.url}: {str(reason)[:200]}")
    if not _status_ok(status, p.expect_status):
        return Result("crit", f"HTTP {status} (expected {p.expect_status}) in {ms:.0f} ms")
    if p.contains and p.contains.encode() not in body:
        return Result("crit", f"HTTP {status}, body does not contain {p.contains!r}")
    state = grade(ms, c.comparison, c.warn, c.crit)
    return Result(state, f"HTTP {status} in {ms:.0f} ms", {"latency_ms": ms})


async def _backup(c: Check, proxmox: ProxmoxAccess | None) -> Result:
    p = BackupParams.model_validate(c.params)
    if proxmox is None:
        return Result("unknown", "Proxmox access not available")
    try:
        audit = await collect_backups(
            proxmox, c.node_id, p.max_age_h * 3600 if p.max_age_h else None
        )
    except PveError as exc:
        return Result("unknown", f"Proxmox: {exc.code}")
    skipped = set(p.ignore_vmids)
    kept = [g for g in audit["guests"] if int(g["vmid"]) not in skipped]
    s: dict[str, int] = {}
    for g in kept:
        s[g["status"]] = s.get(g["status"], 0) + 1
    note = (
        f" ({len(audit['guests']) - len(kept)} ignored)"
        if len(kept) != len(audit["guests"])
        else ""
    )
    bad = s.get("failed", 0) + s.get("missing", 0)
    attention = s.get("stale", 0) + s.get("unscheduled", 0)
    if not bad and not attention:
        return Result("ok", f"{s.get('ok', 0)} guests with a recent backup{note}", {"attention": 0})
    rows = [g for g in kept if g["status"] != "ok"]
    shown = ", ".join(f"{g['vmid']} {g['status']}" for g in rows[:8])
    if len(rows) > 8:
        shown += f" (+{len(rows) - 8})"
    head = f"{bad} failed or missing, {attention} stale or unscheduled"
    return Result(
        "crit" if bad else "warn", f"{head}: {shown}{note}", {"attention": bad + attention}
    )


PROBE_ERRORS = probes.base.ERRORS

# SNMP read error code -> the state and the text shown for it
SNMP_ERRORS: dict[str, tuple[State, str]] = {
    "no_snmp_capability": ("unknown", "the node has no enabled SNMP capability"),
    "no_credential": ("unknown", "the SNMP capability has no credential"),
    "credential_kind_mismatch": ("unknown", "the credential does not match the SNMP version"),
    "vault_unavailable": ("unknown", "the vault is not available"),
    "no_such_object": ("unknown", "the OID does not exist on the device"),
    "timeout": ("crit", "no answer from the device (timeout)"),
    "authentication_failed": ("crit", "SNMPv3 authentication failed"),
    "engine_unknown": ("crit", "SNMPv3 engine not known to the device"),
    "pdu_error": ("crit", "the device answered with an SNMP error"),
    "request_failed": ("crit", "the SNMP request failed"),
}


def evaluate_snmp(c: Check, reading: Reading) -> Result:
    """Grades one SNMP reading. `reading` comes from snmp_poll.get (or a fake in tests)."""
    p = SnmpParams.model_validate(c.params)
    if reading.error:
        state, why = SNMP_ERRORS.get(reading.error, ("crit", "SNMP error"))
        return Result(state, f"{p.oid}: {why}")
    if c.comparison is None:
        perf = {"value": reading.number} if reading.number is not None else {}
        return Result("ok", f"{p.oid} = {reading.text}", perf)
    if reading.number is None:
        return Result("unknown", f"{p.oid} is not numeric: {reading.text}")
    value = reading.number * p.scale
    state = grade(value, c.comparison, c.warn, c.crit)
    op = ">" if c.comparison == "gt" else "<"
    limits = f" (warn {op} {_fmt(c.warn) if c.warn is not None else '-'},"
    limits += f" crit {op} {_fmt(c.crit) if c.crit is not None else '-'})"
    return Result(state, f"{p.oid} = {_fmt(value)}{limits}", {"value": value})


async def evaluate_probe(ctx: probes.Ctx, c: Check) -> Result:
    """One probe read by its connector. A service that cannot be read is an UNKNOWN or CRIT result
    (see probes.base.ERRORS), never an exception."""
    p = ProbeParams.model_validate(c.params)
    probe = probes.CATALOG[p.probe]
    try:
        value, summary = await probes.read(ctx, probe, c.node_id, c.address, p.args, p.timeout_s)
    except probes.ProbeError as exc:
        state, why = PROBE_ERRORS.get(exc.code, ("unknown", "the probe failed"))
        extra = f" ({exc.detail})" if exc.detail else ""
        return Result(state, f"{probe.name}: {why}{extra}")
    state = grade(value, c.comparison, c.warn, c.crit)
    if c.comparison is not None:
        op = ">" if c.comparison == "gt" else "<"
        limits = f" (warn {op} {_fmt(c.warn) if c.warn is not None else '-'},"
        summary += f"{limits} crit {op} {_fmt(c.crit) if c.crit is not None else '-'})"
    return Result(state, summary, {"value": value})


def grade_service(unit: str, output: str) -> Result:
    """`systemctl is-active` prints one word: active is ok, activating or reloading is a warning,
    anything else (inactive, failed, unknown) is critical."""
    lines = output.strip().splitlines()
    state = lines[0].strip() if lines else ""
    if state == "active":
        return Result("ok", f"{unit} is active")
    if state in ("activating", "reloading"):
        return Result("warn", f"{unit} is {state}")
    return Result("crit", f"{unit} is {state or 'not reported'}")


def grade_process(c: Check, exit_code: int | None, output: str) -> Result:
    """`pgrep -c` prints the number of matches (and exits 1 when it is 0)."""
    p = ProcessParams.model_validate(c.params)
    word = output.strip().splitlines()[0].strip() if output.strip() else ""
    if not word.isdigit():
        return Result("unknown", f"pgrep failed (exit {exit_code}): {word[:120] or 'no output'}")
    n = int(word)
    what = f"named {p.pattern}" if p.match == "name" else f"with {p.pattern!r} in the command line"
    if n >= p.min_count:
        return Result("ok", f"{n} process(es) {what}", {"processes": n})
    return Result("crit", f"{n} process(es) {what}, expected {p.min_count}", {"processes": n})


def grade_logs(c: Check, exit_code: int | None, output: str, truncated: bool = False) -> Result:
    """Counts the lines with one of the words; no thresholds: any line is critical."""
    p = LogsParams.model_validate(c.params)
    if exit_code not in (0, None):
        first = output.strip().splitlines()[0] if output.strip() else ""
        return Result("unknown", f"cannot read the log (exit {exit_code}): {first[:160]}")
    words = [w.casefold() for w in p.words]
    hits = [line for line in output.splitlines() if any(w in line.casefold() for w in words)]
    n = len(hits)
    where = p.unit if p.source == "unit" else p.path
    window = f"last {p.since_min} min" if p.source == "unit" else f"last {p.last_lines} lines"
    note = " (output truncated)" if truncated else ""
    state = grade(n, c.comparison, c.warn, c.crit) if c.comparison else ("crit" if n else "ok")
    if not n:
        return Result("ok", f"{where}: no error lines in the {window}{note}", {"matches": 0})
    sample = hits[-1].strip()[:160]
    return Result(
        state,
        f"{where}: {n} line(s) with errors in the {window}{note}. Last: {sample}",
        {"matches": n},
    )


async def evaluate(
    conn: AsyncConnection,
    c: Check,
    agent_online: bool,
    last_seen: datetime | None,
    proxmox: ProxmoxAccess | None = None,
) -> Result:
    """One evaluation; never raises (an error is an UNKNOWN result)."""
    try:
        if c.kind == "backup":
            return await _backup(c, proxmox)
        if c.kind == "host":
            if agent_online:
                return Result("ok", "Agent connected")
            seen = last_seen.strftime("%Y-%m-%d %H:%M:%S UTC") if last_seen else "never"
            return Result("crit", f"Agent not connected (last seen {seen})")
        if c.kind == "metric":
            return await _metric(conn, c)
        if c.kind == "forecast":
            return await _forecast(conn, c)
        if c.kind == "systemd":
            return await _systemd(conn, c)
        if c.kind == "port":
            return await _port(conn, c)
        if c.kind == "tcp":
            return await _tcp(c)
        if c.kind == "http":
            return await _http(c)
        return Result("unknown", f"Unknown check kind {c.kind}")
    except Exception as exc:  # noqa: BLE001 - a broken check must not stop the engine
        return Result("unknown", f"Check error: {type(exc).__name__}")


def clip(output: str) -> str:
    output = re.sub(r"\s+", " ", output).strip()
    return output if len(output) <= MAX_OUTPUT else output[: MAX_OUTPUT - 1] + "…"
