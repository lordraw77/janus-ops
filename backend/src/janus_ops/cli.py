"""`janus-ops` command line: serve | migrate | setup | lan-scan | snmp-trap | version ..."""

import argparse
import logging
import sys
from typing import Any

from pydantic import ValidationError

from janus_ops import __version__

log = logging.getLogger("janus_ops")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="janus-ops", description="Janus-Ops control plane")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the HTTP server (API + web UI)")
    sub.add_parser("migrate", help="apply database migrations up to the latest revision")
    sub.add_parser(
        "setup",
        help="migrate, then create the initial administrator from JANUS_ADMIN_* if missing",
    )
    sub.add_parser("version", help="print the version and exit")
    sub.add_parser(
        "lan-scan", help="run the LAN scanner alone (compose profile lan-watch, host network)"
    )
    sub.add_parser(
        "snmp-trap", help="run the SNMP trap receiver alone (compose profile snmp-traps)"
    )
    sub.add_parser("syslog", help="run the syslog receiver (compose profile syslog)")
    sc = sub.add_parser(
        "secrets", help="where the master key lives: status, or move it between backends (FR-86)"
    )
    sc_sub = sc.add_subparsers(dest="secrets_command", required=True)
    sc_sub.add_parser("status", help="how many secrets are wrapped by each backend")
    mv = sc_sub.add_parser("migrate", help="re-wrap the data keys with another backend")
    mv.add_argument("--to", required=True, choices=["local", "openbao-transit", "openbao-kv"])
    pr = sc_sub.add_parser("prune", help="list (or remove) secrets in KV that no record uses")
    pr.add_argument("--apply", action="store_true", help="remove them; without it only list")
    kg = sub.add_parser(
        "agent-keygen",
        help="generate the agent release key pair (run it OFF the server; keep the private key)",
    )
    kg.add_argument("--private-key", required=True, help="where to write the private key (0600)")
    sg = sub.add_parser(
        "agent-sign", help="sign the agent binaries in a directory with the release private key"
    )
    sg.add_argument("--private-key", required=True)
    sg.add_argument(
        "--dir",
        required=True,
        help="directory with janus-agent-linux-<arch> and janus-agent-windows-amd64.exe",
    )
    sg.add_argument("--agent-version", required=True, help="version of these binaries, e.g. 0.3.0")
    vf = sub.add_parser(
        "agent-verify",
        help="check the signed agent binaries in a directory against the release public key",
    )
    vf.add_argument("--dir", required=True, help="directory with the agent binaries + .sig")
    vf.add_argument("--public-key", required=True, help="base64 ed25519 release public key")
    vf.add_argument("--agent-version", help="also require exactly this version")
    ip = sub.add_parser(
        "ai-import-providers",
        help="create AI providers from API keys in the environment or in a KEY=VALUE file",
    )
    ip.add_argument("--env-file", help="read KEY=VALUE lines from this file ('-' = standard input)")
    bg = sub.add_parser(
        "breakglass", help="create the break-glass admin account or rotate its password"
    )
    bg.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from standard input instead of prompting",
    )
    return parser


def _read_password(from_stdin: bool) -> str | None:
    import getpass

    from janus_ops.auth.passwords import MIN_LENGTH

    if from_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass(f"Break-glass password (min {MIN_LENGTH} chars): ")
        if getpass.getpass("Repeat: ") != password:
            print("janus-ops: passwords do not match", file=sys.stderr)
            return None
    if len(password) < MIN_LENGTH:
        print(f"janus-ops: password must be at least {MIN_LENGTH} characters", file=sys.stderr)
        return None
    return password


def _release_command(args: argparse.Namespace) -> int:
    """Release key handling: needs no server configuration and no secrets of the server."""
    import base64
    import json
    import os
    from pathlib import Path

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from janus_ops.agents import update

    if args.command == "agent-verify":
        failed = checked = 0
        for arch in update.ARCHES:
            if not (Path(args.dir) / update.binary_name(arch)).is_file():
                continue
            checked += 1
            try:
                release = update.load_release(Path(args.dir), arch, args.public_key)
            except update.UpdateError as exc:
                print(f"FAIL {arch}: {exc.code}")
                failed += 1
                continue
            if args.agent_version and release.version != args.agent_version:
                print(f"FAIL {arch}: signed as {release.version}, expected {args.agent_version}")
                failed += 1
                continue
            print(f"ok   {arch} {release.version} sha256={release.sha256[:16]}…")
        if not checked:
            print("janus-ops: no agent binaries found", file=sys.stderr)
            return 1
        return 1 if failed else 0

    key_path = Path(args.private_key)
    if args.command == "agent-keygen":
        if key_path.exists():
            print(f"janus-ops: {key_path} already exists", file=sys.stderr)
            return 2
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        public = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        print("Public key (JANUS_AGENT_RELEASE_PUBLIC_KEY on the server):")
        print(base64.b64encode(public).decode())
        return 0

    if not update.VERSION_RE.match(args.agent_version):
        print("janus-ops: --agent-version must look like 0.3.0", file=sys.stderr)
        return 2
    try:
        loaded = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError):
        print("janus-ops: cannot read the private key", file=sys.stderr)
        return 2
    if not isinstance(loaded, Ed25519PrivateKey):
        print("janus-ops: the key is not an ed25519 key", file=sys.stderr)
        return 2
    signed = 0
    for arch in update.ARCHES:
        binary = Path(args.dir) / update.binary_name(arch)
        if not binary.is_file():
            continue
        meta = update.sign(loaded, args.agent_version, arch, binary.read_bytes())
        binary.with_name(binary.name + ".sig").write_text(json.dumps(meta, indent=2) + "\n")
        print(f"signed {binary.name} {args.agent_version} sha256={meta['sha256'][:16]}…")
        signed += 1
    if not signed:
        print("janus-ops: no agent binaries found", file=sys.stderr)
        return 1
    return 0


def _secrets_command(args: argparse.Namespace, settings: Any) -> int:
    import asyncio

    from janus_ops import secrets_migrate
    from janus_ops.crypto import DecryptionError
    from janus_ops.db import create_engine
    from janus_ops.transit import build_box, build_kv
    from janus_ops.vault import VaultUnavailable

    async def run() -> int:
        engine = create_engine(settings)
        try:
            if args.secrets_command == "status":
                for table, counts in (await secrets_migrate.status(engine)).items():
                    print(f"{table}: {counts or '-'}")
                return 0
            try:
                if args.secrets_command == "prune":
                    kv = build_kv(settings, force=True)
                    if kv is None:
                        raise ValueError("the secret manager is not configured")
                    found = sorted(await secrets_migrate.orphans(engine, kv))
                    for entity_id in found:
                        if args.apply:
                            kv.delete(entity_id)
                        print(("removed " if args.apply else "orphan ") + entity_id)
                    print(f"{len(found)} secret(s) in KV that no record uses")
                    return 0
                envelope = "openbao-transit" if args.to == "openbao-kv" else args.to
                box = build_box(settings, primary=envelope)
                if box is None:
                    print("janus-ops: no master key is configured", file=sys.stderr)
                    return 2
                try:
                    store = build_kv(settings, force=True)
                except ValueError:
                    store = None  # no secret manager: only a local key, nothing in KV to read
                report = await secrets_migrate.migrate(engine, box, args.to, store)
            except ValueError as exc:
                print(f"janus-ops: {exc}", file=sys.stderr)
                return 2
            except (DecryptionError, VaultUnavailable) as exc:
                print(
                    f"janus-ops: nothing was changed: {type(exc).__name__}: {exc}", file=sys.stderr
                )
                return 1
            moved, already = report.moved or "-", report.already or "-"
            print(f"moved {report.total_moved}: {moved}; already there: {already}")
            if report.left_in_kv:
                print(f"copies left in KV: {len(report.left_in_kv)}: run `secrets prune --apply`")
            return 0
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _import_providers_command(args: argparse.Namespace, settings: Any) -> int:
    import asyncio

    from janus_ops.ai import providers_import
    from janus_ops.db import create_engine
    from janus_ops.transit import build_box, build_kv
    from janus_ops.vault import Vault

    if args.env_file:
        raw = sys.stdin.read() if args.env_file == "-" else open(args.env_file).read()  # noqa: SIM115
        env = providers_import.read_env_file(raw.splitlines())
    else:
        env = providers_import.environment()

    async def run() -> int:
        engine = create_engine(settings)
        try:
            vault = Vault(build_box(settings), build_kv(settings))
            if not vault.available:
                print(
                    "janus-ops: the vault is not available: keys cannot be stored", file=sys.stderr
                )
                return 2
            results = await providers_import.import_providers(engine, vault, env)
        finally:
            await engine.dispose()
        for r in results:
            extra = f" ({r.models} models)" if r.status == "created" else ""
            note = f": {r.note}" if r.note else ""
            print(f"{r.slug}: {r.status}{extra}{note}")
        if not results:
            print("no provider key found")
        return 1 if any(r.status == "failed" for r in results) else 0

    return asyncio.run(run())


async def _worker(command: str, settings: Any) -> int:
    """A background worker as a process of its own: the container exits if it cannot run."""
    if command == "snmp-trap":
        from janus_ops.monitoring import snmp_trap

        return await snmp_trap.run_standalone(settings)
    if command == "syslog":
        from janus_ops.monitoring import syslog

        return await syslog.run_standalone(settings)

    from janus_ops.db import create_engine
    from janus_ops.inventory import lan

    db = create_engine(settings)
    try:
        log.info("LAN scanner started")
        await lan.loop(db)
    finally:
        await db.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0

    if args.command in ("agent-keygen", "agent-sign", "agent-verify"):
        return _release_command(args)

    # Imported lazily so `version` works without any configuration
    from janus_ops.config import get_settings
    from janus_ops.logsetup import configure_logging

    try:
        settings = get_settings()
    except ValidationError as exc:
        # Report which variables are wrong, never their values
        problems = [
            "JANUS_" + str(err["loc"][0]).upper() if err["loc"] else str(err["msg"])
            for err in exc.errors()
        ]
        print(f"janus-ops: invalid configuration: {'; '.join(problems)}", file=sys.stderr)
        return 2

    configure_logging(settings.log_level)

    if args.command == "ai-import-providers":
        return _import_providers_command(args, settings)

    if args.command in ("migrate", "setup"):
        from alembic import command

        from janus_ops.db import alembic_config

        log.info("applying migrations")
        command.upgrade(alembic_config(settings.database_url.get_secret_value()), "head")
        log.info("migrations applied")
        if args.command == "migrate":
            return 0

        import asyncio

        from janus_ops.directory import DirectoryError
        from janus_ops.setup import SetupError, ensure_admin

        try:
            asyncio.run(ensure_admin(settings))
        except SetupError as exc:
            print(f"janus-ops: {exc}", file=sys.stderr)
            return 2
        except DirectoryError as exc:
            log.error("initial administrator not created", extra={"error": exc.code})
            return 1
        return 0

    if args.command == "secrets":
        return _secrets_command(args, settings)

    if args.command in ("lan-scan", "snmp-trap", "syslog"):
        import asyncio

        return asyncio.run(_worker(args.command, settings))

    if args.command == "breakglass":
        import asyncio

        from janus_ops.auth.breakglass import BreakglassError, set_password

        password = _read_password(args.password_stdin)
        if password is None:
            return 1
        try:
            outcome = asyncio.run(set_password(settings, password))
        except BreakglassError as exc:
            print(f"janus-ops: {exc}", file=sys.stderr)
            return 1
        print(f"break-glass account '{settings.breakglass_username}' {outcome}")
        return 0

    import uvicorn

    from janus_ops.main import create_app

    log.info("starting", extra={"version": __version__, "port": settings.port})
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,  # client IPs are personal data; privileged actions go to the audit log
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
