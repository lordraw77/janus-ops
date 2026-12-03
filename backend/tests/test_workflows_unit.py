"""Workflow definitions (FR-80): what a definition may contain, and when a step waits for a
person. No database and no agent."""

import uuid

import pytest
from pydantic import ValidationError

from janus_ops.workflows.model import (
    DefinitionIn,
    condition_met,
    describe,
    exec_nodes,
    needs_approval,
    render,
    target_nodes,
)

NODE = str(uuid.UUID("00000000-0000-0000-0000-00000000000a"))
OTHER = str(uuid.UUID("00000000-0000-0000-0000-00000000000b"))


def _definition(
    steps: list[dict[str, object]], trigger: dict[str, object] | None = None
) -> dict[str, object]:
    return {"trigger": trigger or {"type": "manual"}, "steps": steps}


def test_a_notify_step_needs_no_approval() -> None:
    d = DefinitionIn.model_validate(
        _definition(
            [{"id": "a", "action": "notify", "params": {"channel_id": NODE, "message": "hi"}}]
        )
    )
    assert [needs_approval(s) for s in d.normal()["steps"]] == [False]


def test_a_destructive_exec_waits_for_approval_and_a_read_only_one_does_not() -> None:
    steps = [
        {"id": "clean", "action": "exec", "params": {"node_id": NODE, "command": "rm -rf /tmp/x"}},
        {
            "id": "look",
            "action": "exec",
            "params": {"node_id": NODE, "command": "uptime", "read_only": True},
        },
    ]
    out = DefinitionIn.model_validate(_definition(steps)).normal()["steps"]
    assert [needs_approval(s) for s in out] == [True, False]


def test_a_notify_step_without_a_channel_is_refused() -> None:
    with pytest.raises(ValidationError):
        DefinitionIn.model_validate(
            _definition([{"id": "a", "action": "notify", "params": {"message": "x"}}])
        )


def test_an_approval_step_always_waits() -> None:
    d = DefinitionIn.model_validate(
        _definition([{"id": "ok", "action": "approval", "params": {"reason": "go?"}}])
    )
    assert needs_approval(d.normal()["steps"][0]) is True


def test_exec_nodes_are_listed_for_the_scope_check() -> None:
    steps = [
        {
            "id": "a",
            "action": "exec",
            "params": {"node_id": NODE, "command": "uptime", "read_only": True},
        },
        {"id": "b", "action": "notify", "params": {"channel_id": NODE, "message": "x"}},
    ]
    assert exec_nodes(DefinitionIn.model_validate(_definition(steps)).normal()) == {NODE}


@pytest.mark.parametrize(
    "definition",
    [
        _definition([]),  # no steps
        _definition(
            [{"id": "a", "action": "notify", "params": {"channel_id": NODE, "message": "x"}}] * 2
        ),  # same id
        _definition([{"id": "A!", "action": "notify", "params": {"message": "x"}}]),  # bad id
        _definition([{"id": "a", "action": "exec", "params": {"command": "uptime"}}]),  # no node
        _definition(
            [
                {
                    "id": "a",
                    "action": "exec",
                    "params": {"node_id": NODE, "command": "x", "shell": True},
                }
            ]
        ),
        _definition(
            [{"id": "a", "action": "notify", "params": {"channel_id": NODE, "message": "x"}}],
            {"type": "cron"},
        ),
        _definition(
            [{"id": "a", "action": "notify", "params": {"channel_id": NODE, "message": "x"}}],
            {"type": "interval"},
        ),
        _definition(
            [{"id": "a", "action": "notify", "params": {"channel_id": NODE, "message": "x"}}],
            {"type": "manual", "interval_s": 60},
        ),
    ],
)
def test_invalid_definitions_are_refused(definition: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DefinitionIn.model_validate(definition)


def test_an_interval_trigger_needs_a_period_of_at_least_a_minute() -> None:
    ok = _definition(
        [{"id": "a", "action": "notify", "params": {"channel_id": NODE, "message": "x"}}],
        {"type": "interval", "interval_s": 60},
    )
    DefinitionIn.model_validate(ok)
    bad = _definition(
        [{"id": "a", "action": "notify", "params": {"channel_id": NODE, "message": "x"}}],
        {"type": "interval", "interval_s": 30},
    )
    with pytest.raises(ValidationError):
        DefinitionIn.model_validate(bad)


def _wf(*steps: dict[str, object]) -> dict[str, object]:
    return {"trigger": {"type": "manual"}, "steps": list(steps)}


def _approval(step_id: str, **extra: object) -> dict[str, object]:
    return {"id": step_id, "action": "approval", "params": {}, **extra}


def test_a_condition_may_only_refer_to_an_earlier_step() -> None:
    DefinitionIn.model_validate(_wf(_approval("a"), _approval("b", when={"step": "a"})))
    for bad in ("b", "later", "missing"):
        with pytest.raises(ValueError, match="earlier step"):
            DefinitionIn.model_validate(_wf(_approval("a", when={"step": bad}), _approval("later")))


def test_condition_fields_are_closed() -> None:
    with pytest.raises(ValueError):
        DefinitionIn.model_validate(
            _wf(_approval("a"), _approval("b", when={"step": "a", "shell": "x"}))
        )
    with pytest.raises(ValueError):
        DefinitionIn.model_validate(
            _wf(_approval("a"), _approval("b", when={"step": "a", "outcome": "maybe"}))
        )


def test_the_normal_form_keeps_conditions_and_drops_empty_ones() -> None:
    d = DefinitionIn.model_validate(
        _wf(_approval("a", on_failure="continue"), _approval("b", when={"step": "a"}))
    ).normal()
    assert d["steps"][0]["on_failure"] == "continue"
    assert "when" not in d["steps"][0]
    assert d["steps"][1]["when"] == {"step": "a", "outcome": "ok"}


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (None, True),
        ({"step": "a"}, True),
        ({"step": "a", "outcome": "failed"}, False),
        ({"step": "b", "outcome": "failed"}, True),
        ({"step": "c", "outcome": "skipped"}, True),
        ({"step": "c"}, False),
        ({"step": "a", "contains": "disk full"}, False),
        ({"step": "a", "contains": "all good"}, True),
        ({"step": "missing"}, False),
    ],
)
def test_condition_met(when: dict[str, object] | None, expected: bool) -> None:
    results = {"a": ("done", "all good"), "b": ("failed", "exit 1"), "c": ("skipped", "")}
    assert condition_met(when, results) is expected


def test_a_webhook_trigger_takes_no_options() -> None:
    DefinitionIn.model_validate({"trigger": {"type": "webhook"}, "steps": [_approval("a")]})
    with pytest.raises(ValueError):
        DefinitionIn.model_validate(
            {"trigger": {"type": "webhook", "interval_s": 60}, "steps": [_approval("a")]}
        )


def test_the_webhook_signature() -> None:
    import hashlib
    import hmac

    from janus_ops.workflows.router import verify_signature

    body = b'{"x": 1}'
    good = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert verify_signature("s3cret", body, good)
    assert not verify_signature("other", body, good)
    assert not verify_signature("s3cret", b"{}", good)
    assert not verify_signature("s3cret", body, "")


def test_the_position_drawn_by_the_visual_editor_is_kept_and_bounded() -> None:
    step = {"id": "a", "action": "approval", "params": {}, "ui": {"x": 12.5, "y": -40}}
    kept = DefinitionIn.model_validate(_wf(step)).normal()
    assert kept["steps"][0]["ui"] == {"x": 12.5, "y": -40}
    plain = DefinitionIn.model_validate(_wf(_approval("a"))).normal()
    assert "ui" not in plain["steps"][0]  # a step drawn by hand keeps no empty extras
    for bad in ({"x": 1}, {"x": 1, "y": 2, "z": 3}, {"x": 10**7, "y": 0}, {"x": "left", "y": 0}):
        with pytest.raises(ValidationError):
            DefinitionIn.model_validate(_wf({**step, "ui": bad}))


# ---------------------------------------------------------------- management actions


def _one(action: str, params: dict[str, object], **extra: object) -> dict[str, object]:
    step = DefinitionIn.model_validate(
        _definition([{"id": "a", "action": action, "params": params, **extra}])
    )
    return step.normal()["steps"][0]  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("action", "params", "waits"),
    [
        ("service", {"node_id": NODE, "name": "nginx", "op": "restart"}, True),
        ("service", {"node_id": NODE, "name": "nginx", "op": "status"}, False),
        ("process", {"node_id": NODE, "name": "java", "op": "kill"}, True),
        ("process", {"node_id": NODE, "name": "java", "op": "check"}, False),
        ("container", {"node_id": NODE, "name": "web", "op": "stop"}, True),
        ("container", {"node_id": NODE, "name": "web", "op": "status"}, False),
        ("proxmox", {"cluster": NODE, "pve_node": "pve1", "vmid": 101, "op": "reboot"}, True),
        ("proxmox", {"cluster": NODE, "pve_node": "pve1", "vmid": 101, "op": "status"}, False),
        ("http", {"node_id": NODE, "port": 8080}, False),
        ("port", {"node_id": NODE, "port": 22}, False),
        ("wait", {"seconds": 5}, False),
    ],
)
def test_only_the_steps_that_change_something_wait_for_approval(
    action: str, params: dict[str, object], waits: bool
) -> None:
    assert needs_approval(_one(action, params)) is waits


def test_an_unattended_step_runs_without_a_person_but_an_approval_still_waits() -> None:
    step = _one("service", {"node_id": NODE, "name": "nginx", "op": "restart"}, unattended=True)
    assert step["unattended"] is True
    assert needs_approval(step) is False
    approval = _one("approval", {"reason": "go?"}, unattended=True)
    assert needs_approval(approval) is True


def test_the_defaults_are_not_stored() -> None:
    step = _one("wait", {"seconds": 5})
    assert "retries" not in step
    assert "unattended" not in step
    kept = _one("wait", {"seconds": 5}, retries=2, retry_delay_s=30)
    assert (kept["retries"], kept["retry_delay_s"]) == (2, 30)


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("service", {"node_id": NODE, "name": "nginx; reboot"}),
        ("service", {"node_id": NODE, "name": "a b"}),
        ("process", {"node_id": NODE, "name": "java -9"}),
        ("container", {"node_id": NODE, "name": "../etc"}),
        ("service", {"node_id": NODE, "name": "nginx", "shell": "true"}),
        ("http", {"node_id": NODE, "path": "no-slash"}),
        ("http", {"node_id": NODE, "path": "/a b"}),
        ("port", {"node_id": NODE, "port": 70000}),
        ("wait", {"seconds": 601}),
        ("proxmox", {"cluster": NODE, "pve_node": "pve1", "vmid": 101, "op": "snapshot"}),
        ("proxmox", {"cluster": NODE, "pve_node": "pve1;x", "vmid": 101}),
        ("proxmox", {"cluster": NODE, "pve_node": "pve1", "vmid": 5}),
    ],
)
def test_a_wrong_management_step_is_refused(action: str, params: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _one(action, params)


def test_target_nodes_include_every_action_that_names_a_node() -> None:
    steps = [
        {"id": "a", "action": "service", "params": {"node_id": NODE, "name": "x"}},
        {
            "id": "b",
            "action": "proxmox",
            "params": {"cluster": OTHER, "pve_node": "p", "vmid": 100},
        },
        {"id": "c", "action": "wait", "params": {"seconds": 1}},
    ]
    out = DefinitionIn.model_validate(_definition(steps)).normal()
    assert target_nodes(out) == {NODE, OTHER}


def test_a_message_may_quote_an_earlier_step_only() -> None:
    notify = {"channel_id": NODE, "message": "restarted: {{svc.output}} ({{svc.status}})"}
    svc = {"id": "svc", "action": "service", "params": {"node_id": NODE, "name": "x"}}
    DefinitionIn.model_validate(
        _definition([svc, {"id": "n", "action": "notify", "params": notify}])
    )
    with pytest.raises(ValidationError):
        DefinitionIn.model_validate(
            _definition([{"id": "n", "action": "notify", "params": notify}, svc])
        )
    with pytest.raises(ValidationError):
        DefinitionIn.model_validate(
            _definition([{"id": "n", "action": "notify", "params": notify}])
        )


def test_render_fills_output_and_status() -> None:
    results = {"svc": ("done", " active \n"), "bad": ("failed", "boom")}
    assert render("{{ svc.output }}/{{svc.status}}/{{bad.status}}/{{nope.output}}!", results) == (
        "active/ok/failed/!"
    )
    assert len(render("{{bad.output}}", {"bad": ("failed", "x" * 900)})) == 300


def test_describe_says_what_the_step_does() -> None:
    step = _one("service", {"node_id": NODE, "name": "nginx", "op": "restart"})
    assert describe(step) == f"service restart nginx on {NODE}"


def test_every_example_workflow_is_a_valid_definition() -> None:
    import json
    from pathlib import Path

    found = sorted((Path(__file__).resolve().parents[2] / "examples" / "workflows").glob("*.json"))
    assert len(found) >= 4
    for path in found:
        definition = DefinitionIn.model_validate(json.loads(path.read_text()))
        assert definition.steps, path.name


# ---------------------------------------------------------------- alerts as the activation point


def _def(trigger: dict[str, object], *steps: dict[str, object]) -> dict[str, object]:
    return {"trigger": trigger, "steps": list(steps)}


def _step(step_id: str, action: str, **params: object) -> dict[str, object]:
    return {"id": step_id, "action": action, "params": params}


ALERT = {
    "problem_id": "p1",
    "check_id": "c1",
    "node_id": "n1",
    "node_name": "pve1",
    "check_name": "VM 101 running",
    "state": "crit",
    "kind": "probe",
    "probe": "proxmox.vm_running",
    "args": {"vmid": "101"},
    "output": "VM web (101) is stopped",
    "target": "101",
}


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        ({}, True),
        ({"check_id": "c1"}, True),
        ({"check_id": "c2"}, False),
        ({"node_id": "n2"}, False),
        ({"probe": "proxmox.vm_running"}, True),
        ({"probe": "proxmox."}, True),
        ({"probe": "docker."}, False),
        ({"probe": "proxmox.vm_cpu_pct"}, False),
        ({"state": "crit"}, True),
        ({"node_id": "n1", "probe": "proxmox.", "state": "crit"}, True),
    ],
)
def test_alert_filters(trigger: dict[str, object], expected: bool) -> None:
    from janus_ops.workflows.model import alert_matches

    assert alert_matches(trigger, ALERT) is expected
    assert alert_matches({"state": "crit"}, {**ALERT, "state": "warn"}) is False


def test_a_step_takes_its_target_from_the_alert() -> None:
    from janus_ops.workflows.model import StepIn, bind_alert

    vm = StepIn.model_validate(_step("up", "proxmox", from_alert=True, op="start")).model_dump()
    bound = bind_alert(vm, ALERT)["params"]
    assert (bound["cluster"], bound["vmid"], bound["pve_node"]) == ("n1", 101, None)
    stack = StepIn.model_validate(_step("s", "stack", from_alert=True, op="restart")).model_dump()
    with pytest.raises(ValueError, match="alert_has_no_stack"):
        bind_alert(stack, ALERT)
    bound = bind_alert(stack, {**ALERT, "args": {"stack": "web"}})["params"]
    assert (bound["node_id"], bound["project"]) == ("n1", "web")
    box = StepIn.model_validate(_step("c", "container", from_alert=True, op="restart")).model_dump()
    assert bind_alert(box, {**ALERT, "args": {"container": "app"}})["params"]["name"] == "app"
    with pytest.raises(ValueError, match="no_alert"):
        bind_alert(vm, None)
    plain = {"id": "w", "action": "wait", "params": {"seconds": 5}}
    assert bind_alert(plain, None) is plain


def test_from_alert_rules() -> None:
    from janus_ops.workflows.model import DefinitionIn, acts_on_any_alert_node, target_nodes

    start = _step("up", "proxmox", from_alert=True, op="start")
    ok = DefinitionIn.model_validate(_def({"type": "alert", "probe": "proxmox.vm_running"}, start))
    assert acts_on_any_alert_node(ok.normal()) is True
    named = DefinitionIn.model_validate(
        _def({"type": "alert", "node_id": str(uuid.uuid4())}, start)
    )
    assert acts_on_any_alert_node(named.normal()) is False
    assert len(target_nodes(named.normal())) == 1  # the trigger's node is checked against the scope
    with pytest.raises(ValidationError):  # not started by an alert
        DefinitionIn.model_validate(_def({"type": "manual"}, start))
    with pytest.raises(ValidationError):  # the target is the alert's: no explicit one beside it
        DefinitionIn.model_validate(
            _def({"type": "alert"}, _step("x", "proxmox", from_alert=True, vmid=101, op="start"))
        )
    with pytest.raises(ValidationError):  # alert filters belong to the alert trigger
        DefinitionIn.model_validate(_def({"type": "manual", "probe": "proxmox."}, start))
    with pytest.raises(ValidationError):  # not a probe name
        DefinitionIn.model_validate(_def({"type": "alert", "probe": "Bad Name"}, start))


def test_from_alert_steps_still_wait_for_approval_unless_unattended() -> None:
    from janus_ops.workflows.model import StepIn, needs_approval

    step = StepIn.model_validate(_step("up", "proxmox", from_alert=True, op="start")).model_dump()
    assert needs_approval(step) is True
    step["unattended"] = True
    assert needs_approval(step) is False


def test_messages_quote_the_alert() -> None:
    from janus_ops.workflows.model import render

    text = (
        "{{trigger.check}} on {{trigger.node}}: {{trigger.output}}"
        " ({{trigger.target}}) {{s.status}}"
    )
    assert (
        render(text, {"s": ("done", "")}, alert=ALERT)
        == "VM 101 running on pve1: VM web (101) is stopped (101) ok"
    )
    assert render("{{trigger.node}}!", {}) == "!"  # not started by an alert: empty


def test_a_step_may_not_be_called_trigger() -> None:
    from janus_ops.workflows.model import DefinitionIn

    with pytest.raises(ValidationError):
        DefinitionIn.model_validate(_def({"type": "manual"}, _step("trigger", "wait", seconds=5)))
