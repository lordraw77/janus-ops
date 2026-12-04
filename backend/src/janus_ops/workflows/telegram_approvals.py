"""Approvals decided on Telegram (F8+).

An `approval` step with a `channel_id` sends its request to that Telegram channel with two buttons,
Approve and Reject. The server asks Telegram for the taps (`getUpdates`, short polling) while an
approval is waiting on a channel: nothing is exposed to the internet, no webhook is needed.

Who may decide: the Telegram user ids listed in the channel's `approvers`. A tap from anyone else
is answered with a refusal and changes nothing. The decision is recorded like a console one: the
audit entry names `telegram:<user>` as the actor. A Telegram approver is not a console user, so the
scope of nodes does not apply: the list of approvers is the decision of whoever configured the
channel.

Telegram allows one reader of `getUpdates` per bot: a bot with a webhook set, or read by another
program, cannot be used here.
"""

import asyncio
import json
import logging
import urllib.error
import urllib.request
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_ops import __version__, audit
from janus_ops.agents.hub import AgentHub
from janus_ops.monitoring import notify
from janus_ops.vault import Vault

log = logging.getLogger(__name__)

# Set from JANUS_TELEGRAM_APPROVALS when the app starts. Off: no request is sent to Telegram and
# nothing is polled, an approval is decided in the console.
enabled = False

POLL_S = 3
HTTP_TIMEOUT_S = 15
PREFIX = "wf"  # callback data: wf:a:<approval id> (approve) or wf:r:<approval id> (reject)


class TelegramError(Exception):
    """A call to the Telegram Bot API failed; the message holds no token."""


def _api(token: str, method: str, payload: dict[str, Any]) -> Any:
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(  # fixed https host
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": f"Janus-Ops/{__version__}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:  # noqa: S310
            body = json.loads(resp.read(1 << 20))
    except urllib.error.HTTPError as exc:
        raise TelegramError(f"{method}: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise TelegramError(f"{method}: {type(exc).__name__}") from None
    if not body.get("ok"):
        raise TelegramError(f"{method}: {str(body.get('description', 'refused'))[:120]}")
    return body.get("result")


# ------------------------------------------------------------------ pure parts


def request_text(workflow: str, step: str, reason: str, alert_output: str | None) -> str:
    lines = [f"⏳ <b>Approval needed</b> — {notify._html(workflow)}", f"Step <b>{step}</b>"]
    if reason:
        lines.append(notify._html(reason))
    if alert_output:
        lines.append(f"Alert: {notify._html(alert_output)}")
    return "\n".join(lines)[:3500]


def keyboard(approval_id: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Approve", "callback_data": f"{PREFIX}:a:{approval_id}"},
                {"text": "❌ Reject", "callback_data": f"{PREFIX}:r:{approval_id}"},
            ]
        ]
    }


def parse_callback(data: str) -> tuple[bool, str] | None:
    """(approve, approval id) of a button tap, or None when it is not one of ours."""
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != PREFIX or parts[1] not in ("a", "r"):
        return None
    try:
        uuid.UUID(parts[2])
    except ValueError:
        return None
    return parts[1] == "a", parts[2]


def is_approver(config: dict[str, Any], user_id: Any) -> bool:
    approvers = config.get("approvers") or []
    return isinstance(user_id, int) and user_id in approvers


def actor_of(user: dict[str, Any]) -> str:
    name = user.get("username") or user.get("id")
    return f"telegram:{name}"[:100]


def decided_text(base: str, approve: bool, actor: str) -> str:
    verdict = "✅ Approved" if approve else "❌ Rejected"
    return f"{notify._html(base)}\n\n{verdict} by {notify._html(actor)}"[:4000]


# ------------------------------------------------------------------ sending


async def _channel(engine: AsyncEngine, channel_id: str) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT id, kind, config, enabled, secret_ciphertext, secret_nonce, secret_dek"
                    " FROM notification_channel WHERE id = CAST(:id AS uuid)"
                ),
                {"id": channel_id},
            )
        ).first()


def _token(vault: Vault, channel: Any) -> str:
    secret = vault.reveal(
        notify.channel_secret_id(str(channel.id)),
        channel.secret_ciphertext,
        channel.secret_nonce,
        channel.secret_dek,
    )
    return str(secret["token"])


async def request(
    engine: AsyncEngine,
    vault: Vault | None,
    approval_id: str,
    channel_id: str,
    body: str,
) -> None:
    """Sends the request with its buttons. Never raises: when it cannot be sent the approval is
    still pending and can be decided in the console; the audit says it was not delivered."""
    if not enabled:
        return
    try:
        channel = await _channel(engine, channel_id)
        if channel is None or channel.kind != "telegram" or not channel.enabled or vault is None:
            raise TelegramError("channel_unusable")
        if channel.secret_ciphertext is None:
            raise TelegramError("channel_without_token")
        payload: dict[str, Any] = {
            "chat_id": channel.config["chat_id"],
            "text": body,
            "parse_mode": "HTML",
        }
        if channel.config.get("approvers"):
            payload["reply_markup"] = keyboard(approval_id)
        else:
            payload["text"] += "\n\nNo approver is set on this channel: decide in the console."
        token = _token(vault, channel)
        message = await asyncio.to_thread(_api, token, "sendMessage", payload)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE workflow_approval SET channel_id = CAST(:c AS uuid), message_id = :m"
                    " WHERE id = CAST(:a AS uuid)"
                ),
                {"c": channel_id, "m": message["message_id"], "a": approval_id},
            )
    except (TelegramError, KeyError, ValueError, OSError) as exc:
        log.warning("approval %s not sent to Telegram: %s", approval_id, exc)
        async with engine.begin() as conn:
            await audit.append(
                conn,
                action="workflow.approval.telegram_failed",
                actor_name="workflow",
                target_type="workflow_approval",
                target_id=approval_id,
                payload={"channel": channel_id, "error": str(exc)[:200]},
            )


# ------------------------------------------------------------------ receiving


async def _pending_channels(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT DISTINCT c.id, c.kind, c.config, c.enabled, c.secret_ciphertext,"
                        " c.secret_nonce, c.secret_dek"
                        " FROM workflow_approval a"
                        " JOIN notification_channel c ON c.id = a.channel_id"
                        " WHERE a.status = 'pending' AND c.kind = 'telegram' AND c.enabled"
                        " AND c.secret_ciphertext IS NOT NULL"
                    )
                )
            ).all()
        )


async def _find(engine: AsyncEngine, approval_id: str) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT a.id, a.run_id, a.step_id, a.status, a.channel_id, a.message_id,"
                    " w.name AS workflow"
                    " FROM workflow_approval a JOIN workflow_run r ON r.id = a.run_id"
                    " JOIN workflow w ON w.id = r.workflow_id"
                    " WHERE a.id = CAST(:a AS uuid)"
                ),
                {"a": approval_id},
            )
        ).first()


async def handle_callback(
    engine: AsyncEngine,
    hub: AgentHub,
    jobs: set[asyncio.Task[None]],
    vault: Vault,
    channel: Any,
    token: str,
    query: dict[str, Any],
) -> None:
    """One button tap: checks who tapped, decides, and answers Telegram."""
    parsed = parse_callback(str(query.get("data", "")))
    log.info(
        "Telegram tap on channel %s from user %s: %s",
        channel.id,
        (query.get("from") or {}).get("id"),
        "ours" if parsed else "ignored",
    )
    if parsed is None:
        return
    approve, approval_id = parsed

    def answer(note: str) -> Any:
        return asyncio.to_thread(
            _api,
            token,
            "answerCallbackQuery",
            {"callback_query_id": query["id"], "text": note, "show_alert": True},
        )

    user = query.get("from") or {}
    if not is_approver(channel.config, user.get("id")):
        async with engine.begin() as conn:
            await audit.append(
                conn,
                action="workflow.approval.telegram_refused",
                actor_name=actor_of(user),
                target_type="workflow_approval",
                target_id=approval_id,
                payload={"channel": str(channel.id)},
            )
        await answer("You are not allowed to decide this.")
        return
    row = await _find(engine, approval_id)
    # the tap must come from the channel the request was sent to
    if row is None or str(row.channel_id) != str(channel.id):
        await answer("Unknown request.")
        return
    actor = actor_of(user)
    message = query.get("message") or {}
    base = str(message.get("text") or "")
    from janus_ops.workflows import engine as wf  # engine imports this module

    try:
        await wf.decide(engine, hub, jobs, str(row.run_id), row.step_id, approve, actor, "", vault)
        note = "Approved." if approve else "Rejected."
        edited = decided_text(base, approve, actor)
    except LookupError:
        note = "Already decided."
        edited = f"{notify._html(base)}\n\nAlready decided."
    await answer(note)
    if message.get("message_id") and (message.get("chat") or {}).get("id") is not None:
        try:
            await asyncio.to_thread(
                _api,
                token,
                "editMessageText",
                {
                    "chat_id": message["chat"]["id"],
                    "message_id": message["message_id"],
                    "text": edited,
                    "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": []},
                },
            )
        except TelegramError as exc:
            log.warning("approval message not updated: %s", exc)


async def poll_once(
    engine: AsyncEngine,
    hub: AgentHub,
    jobs: set[asyncio.Task[None]],
    vault: Vault,
    offsets: dict[str, int],
) -> int:
    """Reads the taps of every channel with an approval waiting. Returns how many were handled."""
    handled = 0
    for channel in await _pending_channels(engine):
        key = str(channel.id)
        try:
            token = _token(vault, channel)
            updates = await asyncio.to_thread(
                _api,
                token,
                "getUpdates",
                {
                    "offset": offsets.get(key, 0),
                    "timeout": 0,
                    "allowed_updates": ["callback_query"],
                },
            )
        except (TelegramError, KeyError, ValueError) as exc:
            log.warning("Telegram approvals, channel %s: %s", key, exc)
            continue
        if updates:
            log.info("Telegram approvals, channel %s: %d update(s)", key, len(updates))
        for update in updates or []:
            offsets[key] = int(update["update_id"]) + 1
            query = update.get("callback_query")
            if query:
                await handle_callback(engine, hub, jobs, vault, channel, token, query)
                handled += 1
    return handled


async def loop(
    engine: AsyncEngine, hub: AgentHub, jobs: set[asyncio.Task[None]], vault: Vault | None
) -> None:
    """Background loop of the app. Stopped with the app."""
    if vault is None or not enabled:
        return
    offsets: dict[str, int] = {}
    while True:
        try:
            await poll_once(engine, hub, jobs, vault, offsets)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Telegram approvals pass failed")
        await asyncio.sleep(POLL_S)
