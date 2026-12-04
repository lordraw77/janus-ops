"""Approvals decided on Telegram: the buttons, who may tap them, what a tap does. No database, no
network: Telegram and the engine are replaced."""

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from janus_ops.monitoring.router import TelegramConfig
from janus_ops.workflows import engine as wf
from janus_ops.workflows import telegram_approvals as tg
from janus_ops.workflows.model import DefinitionIn

APPROVAL = str(uuid.UUID("00000000-0000-0000-0000-0000000000aa"))
CHANNEL = uuid.UUID("00000000-0000-0000-0000-0000000000cc")
RUN = uuid.UUID("00000000-0000-0000-0000-0000000000dd")


def test_a_button_carries_the_approval_and_fits_telegrams_limit() -> None:
    rows = tg.keyboard(APPROVAL)["inline_keyboard"][0]
    data = [b["callback_data"] for b in rows]
    assert data == [f"wf:a:{APPROVAL}", f"wf:r:{APPROVAL}"]
    assert all(len(d.encode()) <= 64 for d in data)  # Telegram refuses longer callback data


def test_callback_data_is_parsed_and_foreign_data_is_ignored() -> None:
    assert tg.parse_callback(f"wf:a:{APPROVAL}") == (True, APPROVAL)
    assert tg.parse_callback(f"wf:r:{APPROVAL}") == (False, APPROVAL)
    for bad in ("", "wf:a", "wf:x:" + APPROVAL, "other:a:" + APPROVAL, "wf:a:not-a-uuid"):
        assert tg.parse_callback(bad) is None


def test_only_listed_telegram_users_may_approve() -> None:
    config = {"chat_id": "-100", "approvers": [111, 222]}
    assert tg.is_approver(config, 111)
    assert not tg.is_approver(config, 333)
    assert not tg.is_approver(config, "111")  # an id is a number
    assert not tg.is_approver({"chat_id": "-100"}, 111)  # no list = nobody
    assert not tg.is_approver({"chat_id": "-100", "approvers": []}, 111)


def test_the_request_text_escapes_html_and_quotes_the_alert() -> None:
    body = tg.request_text("wf <x>", "s1", "start <vm>?", "VM is stopped & dead")
    assert "&lt;x&gt;" in body and "&lt;vm&gt;" in body and "&amp;" in body
    assert "<x>" not in body
    assert "Alert:" not in tg.request_text("w", "s1", "", None)


def test_the_actor_is_the_telegram_name_or_id() -> None:
    assert tg.actor_of({"id": 5, "username": "sandro"}) == "telegram:sandro"
    assert tg.actor_of({"id": 5}) == "telegram:5"


def test_telegram_config_takes_a_list_of_numeric_approvers() -> None:
    assert TelegramConfig.model_validate({"chat_id": "-100"}).approvers == []
    assert TelegramConfig.model_validate({"chat_id": "-100", "approvers": [1, 2]}).approvers == [
        1,
        2,
    ]
    for bad in ([0], [-5], ["abc"]):
        with pytest.raises(ValidationError):
            TelegramConfig.model_validate({"chat_id": "-100", "approvers": bad})


def test_an_approval_step_may_name_a_channel() -> None:
    d = DefinitionIn.model_validate(
        {
            "trigger": {"type": "manual"},
            "steps": [
                {
                    "id": "s1",
                    "action": "approval",
                    "params": {"reason": "start?", "channel_id": str(CHANNEL)},
                }
            ],
        }
    )
    assert d.steps[0].params["channel_id"] == str(CHANNEL)


class _Fake:
    """Telegram and the engine: records what the tap did."""

    def __init__(self, status_error: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.decisions: list[tuple[str, str, bool, str]] = []
        self.status_error = status_error

    def api(self, token: str, method: str, payload: dict[str, Any]) -> Any:
        self.calls.append((method, payload))

    async def decide(
        self,
        engine: Any,
        hub: Any,
        jobs: Any,
        run_id: str,
        step_id: str,
        approve: bool,
        actor: str,
        reason: str,
        vault: Any,
    ) -> str:
        if self.status_error:
            raise LookupError("no pending approval for this step")
        self.decisions.append((run_id, step_id, approve, actor))
        return "approved" if approve else "rejected"


def _tap(user_id: int, data: str) -> dict[str, Any]:
    return {
        "id": "q1",
        "from": {"id": user_id, "username": "sandro"},
        "data": data,
        "message": {"message_id": 9, "chat": {"id": -100}, "text": "Approval needed"},
    }


def _run(
    monkeypatch: pytest.MonkeyPatch,
    fake: _Fake,
    query: dict[str, Any],
    channel_of_row: uuid.UUID = CHANNEL,
) -> None:
    async def find(engine: Any, approval_id: str) -> Any:
        return SimpleNamespace(run_id=RUN, step_id="s1", channel_id=channel_of_row)

    async def audit_noop(*a: Any, **k: Any) -> None:
        return None

    class _Conn:
        async def __aenter__(self) -> "_Conn":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    engine = SimpleNamespace(begin=lambda: _Conn())
    monkeypatch.setattr(tg, "_api", fake.api)
    monkeypatch.setattr(tg, "_find", find)
    monkeypatch.setattr(tg.audit, "append", audit_noop)
    monkeypatch.setattr(wf, "decide", fake.decide)
    channel = SimpleNamespace(id=CHANNEL, config={"chat_id": "-100", "approvers": [111]})
    asyncio.run(tg.handle_callback(engine, None, set(), None, channel, "tok", query))  # type: ignore[arg-type]


def test_an_approver_taps_approve_and_the_step_is_decided(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake()
    _run(monkeypatch, fake, _tap(111, f"wf:a:{APPROVAL}"))
    assert fake.decisions == [(str(RUN), "s1", True, "telegram:sandro")]
    methods = [m for m, _ in fake.calls]
    assert methods == ["answerCallbackQuery", "editMessageText"]
    edited = fake.calls[1][1]
    assert "Approved by telegram:sandro" in edited["text"]
    assert edited["reply_markup"] == {"inline_keyboard": []}  # the buttons go away


def test_reject_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake()
    _run(monkeypatch, fake, _tap(111, f"wf:r:{APPROVAL}"))
    assert fake.decisions == [(str(RUN), "s1", False, "telegram:sandro")]


def test_a_stranger_decides_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake()
    _run(monkeypatch, fake, _tap(999, f"wf:a:{APPROVAL}"))
    assert fake.decisions == []
    assert [m for m, _ in fake.calls] == ["answerCallbackQuery"]
    assert "not allowed" in fake.calls[0][1]["text"]


def test_a_request_sent_to_another_channel_is_not_decided_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Fake()
    other = uuid.UUID("00000000-0000-0000-0000-0000000000ee")
    _run(monkeypatch, fake, _tap(111, f"wf:a:{APPROVAL}"), channel_of_row=other)
    assert fake.decisions == []
    assert fake.calls[0][1]["text"] == "Unknown request."


def test_a_second_tap_on_a_decided_approval_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake(status_error=True)
    _run(monkeypatch, fake, _tap(111, f"wf:a:{APPROVAL}"))
    assert fake.decisions == []
    assert fake.calls[0][1]["text"] == "Already decided."
    assert "Already decided" in fake.calls[1][1]["text"]


def test_the_feature_is_off_unless_the_setting_turns_it_on() -> None:
    from janus_ops.config import Settings

    assert tg.enabled is False
    assert Settings.model_fields["telegram_approvals"].default is False
