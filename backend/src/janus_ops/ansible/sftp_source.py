"""SFTP and SCP sources (F6, read-only): a directory on a server, stored as versions.

URL: `sftp://[user@]host[:port]/absolute/dir`, or `scp://...` (same shape).
The credential (SSH key or password) is read from the vault for the time of the sync only. The
server host key is pinned on the first sync (trust on first use, stored in the source config) and
checked on every later sync: a changed key refuses the sync. Symbolic links are skipped, and the
same size and count limits as the other sources apply. SCP is for servers that have no SFTP
subsystem (routers, appliances, minimal images): it cannot list or stat, so the directory is
pulled with `scp -r` into a private temporary folder that is watched while it fills (the transfer
stops at the size and count limits), then walked like the SFTP tree. The remote side follows
symbolic links itself (the SCP protocol has no link entries): point the URL at a directory you
trust.
"""

import asyncio
import contextlib
import os
import posixpath
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

import asyncssh
from sqlalchemy import text

from janus_ops.ansible.catalog import (
    MAX_FILE_BYTES,
    MAX_TREE_BYTES,
    MAX_TREE_FILES,
    SKIPPED_DIRS,
    CatalogError,
)
from janus_ops.crypto import DecryptionError
from janus_ops.terminal.connector import HOST_KEY_ALGS
from janus_ops.vault import Vault, VaultUnavailable

MAX_DEPTH = 8
SCP_TIMEOUT_S = 120
SFTP_URL = re.compile(
    r"^(?P<scheme>sftp|scp)://(?:(?P<user>[A-Za-z_][A-Za-z0-9._-]{0,31})@)?"
    r"(?P<host>[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\])"
    r"(?::(?P<port>[0-9]{1,5}))?(?P<path>/[^\s]{0,1024})$"
)


def parse_url(url: str, scheme: str = "sftp") -> dict[str, Any]:
    """Host, port, user and remote directory of an sftp:// or scp:// URL (as `scheme` says).

    Refuses relative paths and `..`.
    """
    match = SFTP_URL.match(url)
    if match is None or match["scheme"] != scheme or ".." in match["path"].split("/"):
        raise CatalogError(f"invalid_{scheme}_url")
    port = int(match["port"] or 22)
    if not 1 <= port <= 65535:
        raise CatalogError(f"invalid_{scheme}_url")
    return {
        "host": match["host"].strip("[]"),
        "port": port,
        "username": match["user"],
        "path": posixpath.normpath(match["path"]),
    }


def canonical_url(config: dict[str, Any], scheme: str = "sftp") -> str:
    user = f"{config['username']}@" if config.get("username") else ""
    host = f"[{config['host']}]" if ":" in config["host"] else config["host"]
    port = f":{config['port']}" if config["port"] != 22 else ""
    return f"{scheme}://{user}{host}{port}{config['path']}"


async def credential_auth(conn: Any, vault: Vault, credential_id: str) -> dict[str, Any]:
    """asyncssh options for the credential of the source (key or password). Vault read here."""
    row = (
        await conn.execute(
            text("SELECT kind, ciphertext, nonce, dek_wrapped FROM credential WHERE id = :id"),
            {"id": credential_id},
        )
    ).first()
    if row is None or row.kind not in ("ssh_key", "ssh_password"):
        raise CatalogError("credential_kind_unsupported")
    try:
        secret = vault.reveal(credential_id, row.ciphertext, row.nonce, row.dek_wrapped)
    except VaultUnavailable:
        raise CatalogError("vault_unavailable") from None
    except DecryptionError:
        raise CatalogError("credential_unreadable") from None
    if secret.get("passphrase"):
        raise CatalogError("passphrase_key_not_supported")
    if row.kind == "ssh_password":
        return {
            "client_keys": None,
            "password": secret["secret"],
            "preferred_auth": "keyboard-interactive,password",
        }
    try:
        key = asyncssh.import_private_key(secret["secret"])
    except (asyncssh.KeyImportError, ValueError):
        raise CatalogError("credential_unreadable") from None
    return {"client_keys": [key], "password": None, "preferred_auth": "publickey"}


async def _connect(
    config: dict[str, Any], auth: dict[str, Any], pinned: str | None, timeout_s: int
) -> tuple[asyncssh.SSHClientConnection, str]:
    """An SSH connection with the host key pinned (learned on the first sync) and its key line."""
    host, port = config["host"], int(config["port"])
    if pinned is None:
        server_key = await asyncssh.get_server_host_key(
            host, port, config=None, server_host_key_algs=HOST_KEY_ALGS
        )
        if server_key is None:
            raise CatalogError("sftp_unreachable")
        pinned_key = server_key
        line = server_key.export_public_key().decode().strip()
    else:
        pinned_key = asyncssh.import_public_key(pinned)
        line = pinned
    conn = await asyncssh.connect(
        host,
        port,
        username=config["username"],
        known_hosts=lambda _h, _a, _p: ([pinned_key], [], [], [], [], [], []),
        connect_timeout=timeout_s,
        agent_path=None,  # never use an agent of the server process
        config=None,  # nor its ~/.ssh/config
        **auth,
    )
    return conn, line


def _tree_size(root: Path) -> tuple[int, int]:
    """Bytes and number of entries below root (links are not followed)."""
    total = count = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        count += len(dirnames) + len(filenames)
        for name in filenames:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(dirpath, name)).st_size
    return total, count


async def _watch(root: Path, task: "asyncio.Task[None]") -> None:
    """Stop the download as soon as the folder passes the limits (SCP cannot be sized first)."""
    while not task.done():
        await asyncio.sleep(0.2)
        size, count = _tree_size(root)
        if size > MAX_TREE_BYTES:
            raise CatalogError("tree_too_large")
        if count > MAX_TREE_FILES:
            raise CatalogError("too_many_files")


def _read_local(root: Path) -> dict[str, bytes]:
    """The downloaded tree as {relative path: bytes}: regular files only, same limits as SFTP."""
    out: dict[str, bytes] = {}
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root)
        if len(rel_dir.parts) > MAX_DEPTH:
            raise CatalogError("tree_too_large")
        dirnames[:] = sorted(d for d in dirnames if d not in SKIPPED_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath, name)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                continue
            total += info.st_size
            if total > MAX_TREE_BYTES:
                raise CatalogError("tree_too_large")
            out[(rel_dir / name).as_posix()] = path.read_bytes()
            if len(out) > MAX_TREE_FILES:
                raise CatalogError("too_many_files")
    return out


def _downloaded_files(dest: Path) -> dict[str, bytes]:
    """The tree below dest; asyncssh puts the remote directory in a folder of its own name."""
    subdirs = [p for p in dest.iterdir() if p.is_dir() and not p.is_symlink()]
    return _read_local(subdirs[0] if len(subdirs) == 1 else dest)


async def fetch_scp(
    config: dict[str, Any], auth: dict[str, Any], pinned: str | None, timeout_s: int
) -> tuple[dict[str, bytes], str]:
    """Files under the remote directory pulled with SCP, and the host key line."""
    try:
        conn, line = await _connect(config, auth, pinned, timeout_s)
        with tempfile.TemporaryDirectory(prefix="janus-scp-") as tmp:
            dest = Path(tmp, "tree")
            await asyncio.to_thread(dest.mkdir, mode=0o700)
            async with conn:
                # A trailing "/." would copy the contents; asyncssh names the folder after the
                # last path segment, so download the directory itself and walk into it.
                job = asyncio.ensure_future(
                    asyncssh.scp((conn, config["path"]), str(dest), recurse=True)
                )
                watcher = asyncio.ensure_future(_watch(dest, job))
                try:
                    done, _ = await asyncio.wait(
                        {job, watcher},
                        timeout=SCP_TIMEOUT_S,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        raise CatalogError("sftp_unreachable")
                    for finished in done:
                        finished.result()  # a limit breach or an SCP error surfaces here
                finally:
                    for t in (job, watcher):
                        t.cancel()
                    await asyncio.gather(job, watcher, return_exceptions=True)
            return await asyncio.to_thread(_downloaded_files, dest), line
    except asyncssh.HostKeyNotVerifiable:
        raise CatalogError("host_key_mismatch") from None
    except asyncssh.PermissionDenied:
        raise CatalogError("auth_failed") from None
    except asyncssh.SFTPError as exc:
        # SCP reports a missing path as a plain failure with the remote message in the reason
        missing = "no such file" in str(exc).lower() or "not found" in str(exc).lower()
        raise CatalogError("sftp_path_not_found" if missing else "sftp_unreachable") from None
    except (OSError, asyncssh.Error, TimeoutError):
        raise CatalogError("sftp_unreachable") from None


async def fetch(
    config: dict[str, Any], auth: dict[str, Any], pinned: str | None, timeout_s: int
) -> tuple[dict[str, bytes], str]:
    """Files under the remote directory, and the host key line (the pinned one, or the new one)."""
    host, port = config["host"], int(config["port"])
    try:
        if pinned is None:
            server_key = await asyncssh.get_server_host_key(
                host, port, config=None, server_host_key_algs=HOST_KEY_ALGS
            )
            if server_key is None:
                raise CatalogError("sftp_unreachable")
            pinned_key = server_key
            line = server_key.export_public_key().decode().strip()
        else:
            pinned_key = asyncssh.import_public_key(pinned)
            line = pinned

        conn = await asyncssh.connect(
            host,
            port,
            username=config["username"],
            known_hosts=lambda _h, _a, _p: ([pinned_key], [], [], [], [], [], []),
            connect_timeout=timeout_s,
            agent_path=None,  # never use an agent of the server process
            config=None,  # nor its ~/.ssh/config
            **auth,
        )
        async with conn, conn.start_sftp_client() as sftp:
            files: dict[str, bytes] = {}
            await _walk(sftp, config["path"], "", files, [0], 0)
        return files, line
    except asyncssh.HostKeyNotVerifiable:
        raise CatalogError("host_key_mismatch") from None
    except asyncssh.PermissionDenied:
        raise CatalogError("auth_failed") from None
    except asyncssh.SFTPNoSuchFile:
        raise CatalogError("sftp_path_not_found") from None
    except (OSError, asyncssh.Error, TimeoutError):
        raise CatalogError("sftp_unreachable") from None


async def _walk(
    sftp: asyncssh.SFTPClient,
    root: str,
    rel: str,
    out: dict[str, bytes],
    total: list[int],
    depth: int,
) -> None:
    if depth > MAX_DEPTH:
        raise CatalogError("tree_too_large")
    base = posixpath.join(root, rel) if rel else root
    for name in sorted(await sftp.listdir(base)):
        if name in (".", ".."):
            continue
        child_rel = posixpath.join(rel, name) if rel else name
        remote = posixpath.join(root, child_rel)
        attrs = await sftp.lstat(remote)
        mode = attrs.permissions or 0
        if stat.S_ISLNK(mode):
            continue
        if stat.S_ISDIR(mode):
            if name not in SKIPPED_DIRS:
                await _walk(sftp, root, child_rel, out, total, depth + 1)
            continue
        if not stat.S_ISREG(mode) or (attrs.size or 0) > MAX_FILE_BYTES:
            continue
        total[0] += attrs.size or 0
        if total[0] > MAX_TREE_BYTES:
            raise CatalogError("tree_too_large")
        async with sftp.open(remote, "rb") as handle:
            data = await handle.read(MAX_FILE_BYTES + 1)
        if not isinstance(data, bytes):
            raise CatalogError("sftp_unreachable")
        if len(data) > MAX_FILE_BYTES:
            continue
        out[child_rel] = data
        if len(out) > MAX_TREE_FILES:
            raise CatalogError("too_many_files")
