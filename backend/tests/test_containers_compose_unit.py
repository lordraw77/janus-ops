"""Compose helpers of the containers router: validation that guards what reaches `sh -c`."""

import asyncio
from typing import ClassVar

import pytest
from fastapi import HTTPException

from janus_ops.containers import router


def test_compose_script_quotes_paths_and_project() -> None:
    script = router._compose_script(["/srv/a b/compose.yaml", "/srv/a b/o.yaml"], "up -d", "shop")
    assert (
        script == "docker compose -p 'shop' -f '/srv/a b/compose.yaml' -f '/srv/a b/o.yaml' up -d"
    )


def test_paths_with_quotes_or_shell_characters_are_refused() -> None:
    for bad in ("/srv/x'; rm -rf /", "/srv/$(id)", "relative/path", "/srv/a`b`", "/srv/a;b"):
        assert not router.ABS_PATH.match(bad)
    assert router.ABS_PATH.match("/opt/stacks/shop/compose.yaml")


def test_project_names_follow_compose_rules() -> None:
    assert router.PROJECT_NAME.match("shop-1_a")
    for bad in ("Shop", "-x", "a b", "a/b", "", "x" * 49):
        assert not router.PROJECT_NAME.match(bad)


def test_body_limits() -> None:
    assert router._body_text("services: {}") == "services: {}"
    with pytest.raises(HTTPException) as big:
        router._body_text("x" * (router.COMPOSE_MAX + 1))
    assert big.value.status_code == 413
    with pytest.raises(HTTPException) as nul:
        router._body_text("a\x00b")
    assert nul.value.status_code == 422


class _FakeRunner:
    calls: ClassVar[list[list[str]]] = []
    compose_ok = True

    def __init__(self, *_a: object) -> None:
        pass

    async def run(self, argv: list[str], _t: int) -> object:
        from types import SimpleNamespace

        type(self).calls.append(argv)
        bad = argv[:3] == ["docker", "compose", "version"] and not type(self).compose_ok
        return SimpleNamespace(exit_code=1 if bad else 0, output="", reason="")

    def close(self) -> None:
        pass


def _request() -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(engine=None, agents=None, vault=None, settings=None)
        )
    )


def test_node_compose_runs_the_cli_of_the_node_over_ssh(monkeypatch: pytest.MonkeyPatch) -> None:
    from janus_ops.containers import router
    from janus_ops.containers.access import DockerHost

    monkeypatch.setattr(router, "GitopsRunner", _FakeRunner)
    _FakeRunner.calls, _FakeRunner.compose_ok = [], True
    host = DockerHost("n1", "n", "prod", "ssh")
    got = asyncio.run(
        router._node_compose(_request(), host, "web", "/d/web", "/d/web/compose.yaml", "x: 1")
    )
    assert got == (0, "")
    assert [c[:3] for c in _FakeRunner.calls][-2:] == [["docker", "compose", "-p"]] * 2
    assert _FakeRunner.calls[1][0] == "sh" and "x: 1" in _FakeRunner.calls[1]


def test_node_compose_falls_back_without_the_compose_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from janus_ops.containers import router
    from janus_ops.containers.access import DockerHost

    monkeypatch.setattr(router, "GitopsRunner", _FakeRunner)
    _FakeRunner.calls, _FakeRunner.compose_ok = [], False
    host = DockerHost("n1", "n", "prod", "ssh")
    assert (
        asyncio.run(router._node_compose(_request(), host, "web", "/d", "/d/c.yaml", "x: 1"))
        is None
    )
    big = "a" * (router.NODE_CONTENT_MAX + 1)
    assert (
        asyncio.run(router._node_compose(_request(), host, "web", "/d", "/d/c.yaml", big)) is None
    )
