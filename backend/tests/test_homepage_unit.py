"""Homepage summary: token handling and the category of a check (no database)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from janus_ops import homepage
from janus_ops.main import create_app
from janus_ops.monitoring import checks
from janus_ops.monitoring.probes import CATALOG

from .conftest import make_settings

TOKEN = "t" * 32
URL = "/api/v1/homepage/summary"


def test_every_probe_has_a_category() -> None:
    for name in CATALOG:
        assert homepage.category("probe", name) != "other", name


def test_every_check_kind_has_a_category() -> None:
    source = Path(checks.__file__).read_text()
    for kind in ("host", "metric", "service", "http", "backup", "logs", "snmp", "fritzbox"):
        assert f'"{kind}"' in source
        assert homepage.category(kind, None) in homepage.CATEGORIES[:-1]
    assert homepage.category("something_new", None) == "other"


def test_token_must_be_long() -> None:
    assert make_settings(homepage_token="").homepage_token is None
    with pytest.raises(ValidationError):
        make_settings(homepage_token="short")


def test_off_without_a_token() -> None:
    with TestClient(create_app(make_settings())) as c:
        assert c.get(URL, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 404


@pytest.mark.parametrize("header", [None, "Bearer " + "x" * 32, "Basic " + TOKEN])
def test_wrong_token_is_refused(header: str | None) -> None:
    with TestClient(create_app(make_settings(homepage_token=TOKEN))) as c:
        r = c.get(URL, headers={"Authorization": header} if header else {})
        assert r.status_code == 401
