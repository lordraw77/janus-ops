"""GitOps deploys (F8, FR-81): a Compose file from a Git repository, run on a node via its agent.

A deploy is a fixed sequence of commands without a shell (see `janus_ops.agents.exec`): clone or
update the checkout under `GITOPS_ROOT`, record the commit, then `docker compose up -d`. The
values that reach argv are validated here and again by the database. A deploy stops at the first
command that fails. Its output is kept, capped, in the run row.
"""

import asyncio
import base64
import logging
import re
import shlex
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_ops import audit
from janus_ops.agents import exec as node_exec
from janus_ops.agents.hub import AgentHub
from janus_ops.config import Settings
from janus_ops.terminal.connector import ConnectError, open_connection
from janus_ops.vault import Vault

GITOPS_ROOT = "/var/lib/janus-ops/gitops"
OUTPUT_KEEP = 64 * 1024
GIT_TIMEOUT_S = 120
GIT_SHORT_TIMEOUT_S = 30
COMPOSE_TIMEOUT_S = 300
DEFAULT_COMPOSE_FILE = "docker-compose.yml"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
COMPOSE_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/-]{0,254}$")
URL_MAX = 2048
SSH_URL_RE = re.compile(r"^ssh://[A-Za-z0-9._-]+@[A-Za-z0-9.-]+(:[0-9]{1,5})?/[A-Za-z0-9._~/-]+$")
SCP_URL_RE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9][A-Za-z0-9.-]*:[A-Za-z0-9._~/-]+$")
log = logging.getLogger(__name__)


class GitopsError(Exception):
    """Invalid input; `code` is stable and shown to the user."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Stack:
    id: str
    name: str
    node_id: str
    repo_url: str
    branch: str
    compose_file: str
    credential_id: str | None = None
    via: str = "agent"  # agent | ssh: how the commands reach the node


def is_ssh_url(value: str) -> bool:
    return value.startswith("ssh://") or not value.startswith("https://")


def validate_name(value: str) -> str:
    if not NAME_RE.fullmatch(value):
        raise GitopsError("invalid_name")
    return value


def validate_repo_url(value: str) -> str:
    """https (token credential) or ssh (deploy key). No secret in the URL: it would be stored in
    clear on the node. An ssh URL carries the user name only (`git@host:org/repo.git`)."""
    if len(value) > URL_MAX or any(c.isspace() for c in value):
        raise GitopsError("invalid_repo_url")
    if not value.startswith("https://"):
        if value.startswith("-") or not (
            SSH_URL_RE.fullmatch(value) or SCP_URL_RE.fullmatch(value)
        ):
            raise GitopsError("invalid_repo_url")
        return value
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        raise GitopsError("invalid_repo_url") from None
    if parts.scheme != "https" or not host or "@" in parts.netloc or parts.query or parts.fragment:
        raise GitopsError("invalid_repo_url")
    if parts.path in ("", "/"):  # a repository path is required (the database checks the same)
        raise GitopsError("invalid_repo_url")
    return value


def validate_branch(value: str) -> str:
    if not BRANCH_RE.fullmatch(value) or ".." in value or value.endswith(("/", ".")):
        raise GitopsError("invalid_branch")
    return value


def validate_compose_file(value: str) -> str:
    if not COMPOSE_RE.fullmatch(value) or value.startswith("/"):
        raise GitopsError("invalid_compose_file")
    if any(part in ("", "..") for part in value.split("/")):
        raise GitopsError("invalid_compose_file")
    return value


def checkout_dir(stack_id: str) -> str:
    # the id is a UUID: it cannot carry a path separator into argv
    return f"{GITOPS_ROOT}/{uuid.UUID(stack_id)}"


@dataclass(frozen=True)
class Step:
    label: str
    argv: list[str]
    timeout_s: int


def _env_no_prompt(*args: str, ssh: str | None = None) -> list[str]:
    # git must fail instead of waiting for credentials that nobody can type
    extra = [f"GIT_SSH_COMMAND={ssh}"] if ssh else []
    return ["env", "GIT_TERMINAL_PROMPT=0", *extra, *args]


def auth_header(username: str | None, token: str) -> str:
    """The HTTP header that carries a git token (Basic: GitHub, GitLab, Gitea, Forgejo accept it).
    It is passed with `git -c`, so it is never written to the checkout's config."""
    raw = f"{username or 'git'}:{token}".encode()
    return "Authorization: Basic " + base64.b64encode(raw).decode()


def ssh_key_dir(stack_id: str) -> str:
    return f"{GITOPS_ROOT}/.ssh-{uuid.UUID(stack_id)}"


def ssh_command(stack_id: str) -> str:
    """GIT_SSH_COMMAND for a deploy key: only that key, no prompt, host keys remembered on the
    node at first use (a changed key is then refused)."""
    key_dir = ssh_key_dir(stack_id)
    return (
        f"ssh -i {key_dir}/key -o IdentitiesOnly=yes -o BatchMode=yes"
        f" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile={GITOPS_ROOT}/known_hosts"
    )


def key_steps(stack: Stack, pem: str) -> tuple[list[Step], list[Step]]:
    """The steps that put a deploy key on the node (mode 0600, in a 0700 directory) and the ones
    that remove it; the removal runs whatever the outcome."""
    key_dir = ssh_key_dir(stack.id)
    write = Step(
        "ssh key",
        [
            "sh",
            "-c",
            'umask 077 && mkdir -p "$1" "$2" && printf "%s\n" "$3" > "$1/key"',
            "sh",
            key_dir,
            GITOPS_ROOT,
            pem.strip(),
        ],
        GIT_SHORT_TIMEOUT_S,
    )
    return [write], [Step("remove key", ["rm", "-rf", key_dir], GIT_SHORT_TIMEOUT_S)]


def plan(
    stack: Stack,
    checkout_exists: bool,
    header: str | None = None,
    ssh_key: bool = False,
) -> list[Step]:
    """The commands of a deploy, in order. Only validated fields are used. `header` is the
    authentication of a private https repository and `ssh_key` tells that a deploy key was put on
    the node (see `key_steps`); both are given only to the commands that reach the network."""
    auth = ["-c", f"http.extraHeader={header}"] if header else []
    directory = checkout_dir(stack.id)
    ssh = ssh_command(stack.id) if ssh_key else None
    steps = [Step("mkdir", ["mkdir", "-p", GITOPS_ROOT], GIT_SHORT_TIMEOUT_S)]
    if checkout_exists:
        steps += [
            Step(
                "git remote",
                _env_no_prompt(
                    "git", "-C", directory, "remote", "set-url", "origin", stack.repo_url
                ),
                GIT_SHORT_TIMEOUT_S,
            ),
            Step(
                "git fetch",
                _env_no_prompt(
                    "git",
                    *auth,
                    "-C",
                    directory,
                    "fetch",
                    "--depth",
                    "1",
                    "origin",
                    stack.branch,
                    ssh=ssh,
                ),
                GIT_TIMEOUT_S,
            ),
            Step(
                "git reset",
                ["git", "-C", directory, "reset", "--hard", "FETCH_HEAD"],
                GIT_SHORT_TIMEOUT_S,
            ),
        ]
    else:
        steps.append(
            Step(
                "git clone",
                _env_no_prompt(
                    "git",
                    *auth,
                    "clone",
                    "--depth",
                    "1",
                    "--branch",
                    stack.branch,
                    "--",
                    stack.repo_url,
                    directory,
                    ssh=ssh,
                ),
                GIT_TIMEOUT_S,
            )
        )
    steps += [
        Step("git commit", ["git", "-C", directory, "rev-parse", "HEAD"], GIT_SHORT_TIMEOUT_S),
        Step(
            "compose up",
            [
                "docker",
                "compose",
                "-p",
                stack.name,
                "-f",
                f"{directory}/{stack.compose_file}",
                "up",
                "-d",
                "--remove-orphans",
            ],
            COMPOSE_TIMEOUT_S,
        ),
    ]
    return steps


def teardown_plan(stack: Stack) -> list[Step]:
    """The commands that take a stack off its node: `compose down` (containers and networks;
    volumes are kept, they hold the data) and the removal of the checkout. The project is found
    by its name, so it works even when the checkout is already gone."""
    return [
        Step(
            "compose down",
            ["docker", "compose", "-p", stack.name, "down", "--remove-orphans"],
            COMPOSE_TIMEOUT_S,
        ),
        Step("remove checkout", ["rm", "-rf", checkout_dir(stack.id)], GIT_SHORT_TIMEOUT_S),
    ]


class Runner:
    """Runs commands on a stack's node: through its agent, or over SSH when the stack asks for it
    (a node without an agent). Both refuse shell syntax by construction: argv, not a line."""

    def __init__(
        self,
        engine: AsyncEngine,
        hub: AgentHub,
        vault: Vault | None,
        settings: Settings | None,
        stack: Stack,
    ) -> None:
        self.engine, self.hub, self.vault, self.settings, self.stack = (
            engine,
            hub,
            vault,
            settings,
            stack,
        )
        self._ssh: Any = None

    async def run(self, argv: list[str], timeout_s: int) -> node_exec.ExecResult:
        if self.stack.via == "agent":
            return await node_exec.run(self.hub, self.stack.node_id, argv, timeout_s)
        return await self._run_ssh(argv, timeout_s)

    async def _run_ssh(self, argv: list[str], timeout_s: int) -> node_exec.ExecResult:
        if self.vault is None or self.settings is None:
            raise node_exec.ExecError("ssh_unavailable")
        if self._ssh is None:
            try:
                self._ssh = await open_connection(
                    self.engine, self.vault, self.settings, self.stack.node_id, ("gitops", "gitops")
                )
            except ConnectError as exc:
                raise node_exec.ExecError(f"ssh_{exc.code}") from None
        timeout_s = max(1, min(timeout_s, node_exec.MAX_TIMEOUT_S))
        try:
            result = await asyncio.wait_for(
                self._ssh.conn.run(
                    shlex.join(argv), check=False, encoding="utf-8", errors="replace"
                ),
                timeout_s,
            )
        except TimeoutError:
            raise node_exec.ExecError("exec_timeout") from None
        except Exception:  # noqa: BLE001 - connection lost mid-run
            self.close()
            raise node_exec.ExecError("ssh_unreachable") from None
        out = f"{result.stdout or ''}{result.stderr or ''}"
        truncated = len(out) > node_exec.MAX_KEEP
        code = result.exit_status if isinstance(result.exit_status, int) else None
        return node_exec.ExecResult(code, f"exit:{code}", out[: node_exec.MAX_KEEP], truncated)

    def close(self) -> None:
        if self._ssh is not None:
            self._ssh.close()
            self._ssh = None


async def teardown(
    hub: AgentHub,
    stack: Stack,
    engine: AsyncEngine | None = None,
    vault: Vault | None = None,
    settings: Settings | None = None,
) -> None:
    """Runs the teardown on the node. Raises GitopsError(`teardown_failed`) at the first failing
    step, so the caller keeps the stack and nothing is forgotten while it still runs."""
    runner = Runner(engine, hub, vault, settings, stack)  # type: ignore[arg-type]
    try:
        for step in teardown_plan(stack):
            result = await runner.run(step.argv, step.timeout_s)
            if result.exit_code != 0:
                log.warning(
                    "gitops teardown step failed: stack=%s step=%s reason=%s",
                    stack.name,
                    step.label,
                    result.reason,
                )
                raise GitopsError("teardown_failed")
    except node_exec.ExecError:
        raise GitopsError("teardown_failed") from None
    finally:
        runner.close()


def stack_from_row(row: Any) -> Stack:
    return Stack(
        id=str(row.id),
        name=row.name,
        node_id=str(row.node_id),
        repo_url=row.repo_url,
        branch=row.branch,
        compose_file=row.compose_file,
        credential_id=str(row.credential_id) if row.credential_id else None,
        via=row.via,
    )


async def refusal(
    engine: AsyncEngine,
    hub: AgentHub,
    stack: Stack,
    vault: Vault | None = None,
) -> str | None:
    """The reason a deploy cannot start now, or None. Checked before a run is recorded."""
    if stack.via == "ssh":
        async with engine.connect() as conn:
            has_ssh = await conn.scalar(
                text(
                    "SELECT 1 FROM node_capability WHERE node_id = CAST(:id AS uuid)"
                    " AND kind = 'ssh' AND enabled AND credential_id IS NOT NULL"
                ),
                {"id": stack.node_id},
            )
        return None if has_ssh else "no_ssh_capability"
    link = hub.get(stack.node_id)
    if link is None:
        return "agent_offline"
    if link.mux is None:
        return "agent_outdated"
    async with engine.connect() as conn:
        if not await node_exec.policy_allows_exec(conn, stack.node_id):
            return "exec_not_allowed"
    return None


@dataclass(frozen=True)
class Auth:
    header: str | None = None  # https: the Authorization header
    pem: str | None = None  # ssh: the deploy key


async def _auth(engine: AsyncEngine, vault: Vault | None, stack: Stack) -> Auth:
    """The authentication of the stack's credential, or none for a public repository.
    Raises GitopsError when the credential cannot be read or does not fit the URL."""
    if stack.credential_id is None:
        return Auth()
    ssh = is_ssh_url(stack.repo_url)
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT kind, username, ciphertext, nonce, dek_wrapped FROM credential"
                    " WHERE id = CAST(:id AS uuid)"
                ),
                {"id": stack.credential_id},
            )
        ).first()
    if row is None or vault is None or row.kind != ("ssh_key" if ssh else "git_token"):
        raise GitopsError("credential_unavailable")
    try:
        secret = vault.reveal(stack.credential_id, row.ciphertext, row.nonce, row.dek_wrapped)
    except Exception:  # noqa: BLE001 - sealed vault, wrong key, KV down: the run is refused
        raise GitopsError("credential_unavailable") from None
    if ssh:
        if secret.get("passphrase"):
            raise GitopsError("passphrase_key_unsupported")
        return Auth(pem=str(secret["secret"]))
    return Auth(header=auth_header(row.username, str(secret["secret"])))


async def execute(
    engine: AsyncEngine,
    hub: AgentHub,
    run_id: str,
    stack: Stack,
    vault: Vault | None = None,
    settings: Settings | None = None,
) -> None:
    """Runs the deploy of an already recorded `running` run and records the outcome."""
    output: list[str] = []
    size = 0
    ran = False
    status = "ok"
    reason: str | None = None
    exit_code: int | None = None
    commit: str | None = None
    runner = Runner(engine, hub, vault, settings, stack)
    cleanup: list[Step] = []
    secrets: list[str] = []
    try:
        auth = await _auth(engine, vault, stack)
        header = auth.header
        if header:
            secrets = [header, header.removeprefix("Authorization: Basic ")]
        steps_before: list[Step] = []
        if auth.pem:
            steps_before, cleanup = key_steps(stack, auth.pem)
            secrets = [auth.pem.strip()]
        probe = await runner.run(
            ["test", "-d", f"{checkout_dir(stack.id)}/.git"], GIT_SHORT_TIMEOUT_S
        )
        exists = probe.exit_code == 0
        for step in [*steps_before, *plan(stack, exists, header, bool(auth.pem))]:
            result = await runner.run(step.argv, step.timeout_s)
            ran = True
            shown = result.output
            for secret in secrets:  # git may echo the command line: a secret never reaches the run
                shown = shown.replace(secret, "[redacted]")
            chunk = f"$ {step.label}\n{shown}"
            if result.truncated:
                chunk += "\n[output truncated]"
            if size < OUTPUT_KEEP:
                output.append(chunk[: OUTPUT_KEEP - size])
            size += len(chunk)
            exit_code = result.exit_code
            if step.label == "git commit" and result.exit_code == 0:
                commit = result.output.strip()[:64] or None
            if result.exit_code != 0:
                status = "failed"
                reason = f"{step.label}: {result.reason}"
                break
    except GitopsError as exc:
        status, reason = "refused", exc.code
    except node_exec.ExecError as exc:
        status = "failed" if ran else "refused"
        reason = exc.code
    except asyncio.CancelledError:
        # shutdown: the run must not stay `running` forever
        status, reason = "failed", "server_stopped"
        await _finish(engine, run_id, stack, status, reason, exit_code, commit, output)
        raise
    except Exception:
        # an unexpected error must not leave the run `running` (it would block later deploys)
        log.exception("gitops deploy failed unexpectedly: stack=%s run=%s", stack.name, run_id)
        status, reason = "failed", "internal_error"
    finally:
        try:
            for step in cleanup:  # the deploy key never stays on the node
                await runner.run(step.argv, step.timeout_s)
        except Exception:  # noqa: BLE001 - best effort; the key file is 0600 in a 0700 directory
            log.warning("gitops: could not remove the deploy key: stack=%s", stack.name)
        runner.close()
    await _finish(engine, run_id, stack, status, reason, exit_code, commit, output)


async def _finish(
    engine: AsyncEngine,
    run_id: str,
    stack: Stack,
    status: str,
    reason: str | None,
    exit_code: int | None,
    commit: str | None,
    output: list[str],
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE gitops_run SET status = :status, reason = :reason, exit_code = :exit,"
                " commit_sha = :commit, output = :output, finished_at = now()"
                " WHERE id = CAST(:id AS uuid)"
            ),
            {
                "status": status,
                "reason": reason,
                "exit": exit_code,
                "commit": commit,
                "output": "".join(output),
                "id": run_id,
            },
        )
        await conn.execute(
            text(
                "UPDATE gitops_stack SET last_run_at = now(), last_status = :status"
                " WHERE id = CAST(:id AS uuid)"
            ),
            {"status": status, "id": stack.id},
        )
        await audit.append(
            conn,
            action="gitops.deploy.finished",
            actor_name="gitops",
            target_type="gitops_stack",
            target_id=stack.name,
            payload={
                "run": run_id,
                "status": status,
                "reason": reason,
                "exit_code": exit_code,
                "commit": commit,
            },
        )
