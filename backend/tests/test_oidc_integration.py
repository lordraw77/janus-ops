"""OIDC sign-in end to end: the console's endpoints, a fake provider, a real database.

Run with: make test/integration
"""

import asyncio
import os
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from janus_ops.auth.oidc import OidcClient
from janus_ops.auth.sessions import COOKIE_NAME
from janus_ops.db import alembic_config
from janus_ops.main import create_app

from .conftest import make_settings
from .oidc_fake import CLIENT_ID, CLIENT_SECRET, ISSUER, REDIRECT, FakeProvider

DB_URL = os.environ.get("JANUS_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DB_URL, reason="test database not configured"),
]


def run_sql(stmt: str, params: dict[str, Any] | None = None) -> list[Any]:
    async def _go() -> list[Any]:
        engine = create_async_engine(DB_URL)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(stmt), params or {})
                return list(result.fetchall()) if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(_go())


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = alembic_config(DB_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield
    command.downgrade(cfg, "base")


@pytest.fixture(autouse=True)
def clean() -> None:
    run_sql("DELETE FROM user_session")
    run_sql("DELETE FROM app_user WHERE NOT is_breakglass")


def make_client(provider: FakeProvider, **overrides: Any) -> TestClient:
    values: dict[str, Any] = {
        "database_url": DB_URL,
        "oidc_issuer": ISSUER,
        "oidc_client_id": CLIENT_ID,
        "oidc_client_secret": CLIENT_SECRET,
        "oidc_redirect_url": REDIRECT,
        "oidc_label": "Company SSO",
    }
    values.update(overrides)
    settings = make_settings(**values)
    app = create_app(settings, directory=None)
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    client.__enter__()
    app.state.oidc = OidcClient(settings, transport=provider.transport())
    return client


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def client(provider: FakeProvider) -> Iterator[TestClient]:
    c = make_client(provider)
    try:
        yield c
    finally:
        c.__exit__(None, None, None)


def bounce_target(r: httpx.Response) -> str:
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    marker = "content='0;url="
    start = r.text.index(marker) + len(marker)
    return r.text[start : r.text.index("'", start)].replace("&amp;", "&")


def sign_in(c: TestClient, provider: FakeProvider) -> httpx.Response:
    start = c.get("/api/v1/auth/oidc/start")
    assert start.status_code == 302, start.text
    location = start.headers["location"]
    assert location.startswith(f"{ISSUER}/auth?")
    code = provider.authorize(location)
    state = parse_qs(urlsplit(location).query)["state"][0]
    return c.get("/api/v1/auth/oidc/callback", params={"code": code, "state": state})


def me(c: TestClient) -> dict[str, Any]:
    r = c.get("/api/v1/auth/me")
    assert r.status_code == 200, r.text
    user: dict[str, Any] = r.json()["user"]
    return user


def last_failure() -> str:
    rows = run_sql(
        "SELECT payload->>'reason' FROM audit_event WHERE action = 'auth.login_failed'"
        " ORDER BY id DESC LIMIT 1"
    )
    return str(rows[0][0])


# ---------------------------------------------------------------- sign-in
def test_info(client: TestClient) -> None:
    assert client.get("/api/v1/auth/oidc").json() == {"enabled": True, "label": "Company SSO"}


def test_info_when_off() -> None:
    with TestClient(create_app(make_settings(database_url=DB_URL), directory=None)) as c:
        assert c.get("/api/v1/auth/oidc").json() == {"enabled": False, "label": None}
        assert c.get("/api/v1/auth/oidc/start").status_code == 404


def test_start_sets_a_lax_cookie_for_the_callback_only(client: TestClient) -> None:
    r = client.get("/api/v1/auth/oidc/start")
    cookie = r.headers["set-cookie"].lower()
    assert "janus_oidc=" in cookie
    assert "path=/api/v1/auth/oidc" in cookie
    assert "samesite=lax" in cookie
    assert "httponly" in cookie and "secure" in cookie


def test_sign_in_opens_a_session(client: TestClient, provider: FakeProvider) -> None:
    r = sign_in(client, provider)
    assert bounce_target(r) == "/"
    assert COOKIE_NAME in r.cookies
    session_cookie = next(h for h in r.headers.get_list("set-cookie") if COOKIE_NAME in h)
    assert "samesite=strict" in session_cookie.lower()
    user = me(client)
    assert user["username"] == "erin"
    assert user["display_name"] == "Erin Example"
    assert user["roles"] == ["operator"]
    assert user["method"] == "oidc"
    row = run_sql(
        "SELECT oidc_issuer, oidc_subject, oidc_roles, ldap_dn, email FROM app_user"
        " WHERE username = 'erin'"
    )[0]
    assert tuple(row) == (ISSUER, "user-1234", ["operator"], None, "erin@example.test")
    payload = run_sql(
        "SELECT payload FROM audit_event WHERE action = 'auth.login' AND actor_name = 'erin'"
    )[0][0]
    assert payload["method"] == "oidc"
    # The password belongs to the provider
    r = client.post(
        "/api/v1/auth/password",
        json={"current_password": "x", "new_password": "a-new-password-1234"},
    )
    assert r.status_code == 409
    assert r.json()["detail"] == "password_managed_externally"


def test_same_subject_is_the_same_account(client: TestClient, provider: FakeProvider) -> None:
    bounce_target(sign_in(client, provider))
    provider.claims = {"preferred_username": "erin.renamed", "groups": ["janus-admins"]}
    bounce_target(sign_in(client, provider))
    rows = run_sql("SELECT username, oidc_roles FROM app_user WHERE oidc_subject = 'user-1234'")
    assert [tuple(r) for r in rows] == [("erin.renamed", ["admin"])]
    assert me(client)["roles"] == ["admin"]


# ---------------------------------------------------------------- refused
def test_state_from_another_flow_is_refused(client: TestClient, provider: FakeProvider) -> None:
    location = client.get("/api/v1/auth/oidc/start").headers["location"]
    code = provider.authorize(location)
    r = client.get("/api/v1/auth/oidc/callback", params={"code": code, "state": "forged"})
    assert bounce_target(r) == "/login?sso_error=oidc_state_mismatch"
    assert COOKIE_NAME not in r.cookies
    assert provider.token_requests == []  # refused before the code was used
    assert last_failure() == "oidc_state_mismatch"


def test_callback_without_the_flow_cookie(provider: FakeProvider) -> None:
    """Login CSRF: a victim's browser opens an attacker's callback link."""
    attacker = make_client(provider)
    victim = make_client(provider)
    try:
        location = attacker.get("/api/v1/auth/oidc/start").headers["location"]
        code = provider.authorize(location)
        state = parse_qs(urlsplit(location).query)["state"][0]
        r = victim.get("/api/v1/auth/oidc/callback", params={"code": code, "state": state})
        assert bounce_target(r) == "/login?sso_error=oidc_flow_expired"
        assert provider.token_requests == []
    finally:
        attacker.__exit__(None, None, None)
        victim.__exit__(None, None, None)


def test_provider_error(client: TestClient) -> None:
    client.get("/api/v1/auth/oidc/start")
    r = client.get("/api/v1/auth/oidc/callback", params={"error": "access_denied"})
    assert bounce_target(r) == "/login?sso_error=oidc_denied"


def test_invalid_token(client: TestClient, provider: FakeProvider) -> None:
    provider.claims = {"aud": "someone-else"}
    assert bounce_target(sign_in(client, provider)) == "/login?sso_error=oidc_invalid_token"
    assert last_failure() == "oidc_invalid_token"


def test_no_role(client: TestClient, provider: FakeProvider) -> None:
    provider.claims = {"groups": ["staff"]}
    assert bounce_target(sign_in(client, provider)) == "/login?sso_error=no_role"
    assert run_sql("SELECT count(*) FROM app_user WHERE username = 'erin'")[0][0] == 0


def test_name_of_an_ldap_user_is_not_taken_over(client: TestClient, provider: FakeProvider) -> None:
    run_sql("INSERT INTO app_user (username, ldap_dn) VALUES ('erin', 'uid=erin,ou=people,dc=x')")
    assert bounce_target(sign_in(client, provider)) == "/login?sso_error=account_conflict"
    rows = run_sql("SELECT ldap_dn, oidc_subject FROM app_user WHERE username = 'erin'")
    assert [tuple(r) for r in rows] == [("uid=erin,ou=people,dc=x", None)]


def test_disabled_user(client: TestClient, provider: FakeProvider) -> None:
    bounce_target(sign_in(client, provider))
    run_sql("UPDATE app_user SET is_active = false WHERE username = 'erin'")
    assert client.get("/api/v1/auth/me").status_code == 401
    assert bounce_target(sign_in(client, provider)) == "/login?sso_error=account_disabled"


# ---------------------------------------------------------------- user management
def test_admin_sees_and_disables_oidc_users(provider: FakeProvider) -> None:
    erin = make_client(provider)
    admin_provider = FakeProvider(
        claims={"sub": "admin-1", "preferred_username": "olga", "groups": ["janus-admins"]}
    )
    admin = make_client(admin_provider)
    try:
        bounce_target(sign_in(erin, provider))
        bounce_target(sign_in(admin, admin_provider))
        users = {u["id"]: u for u in admin.get("/api/v1/users").json()["users"]}
        assert users["erin"]["source"] == "oidc"
        assert users["erin"]["roles"] == ["operator"]
        assert users["olga"]["roles"] == ["admin"]

        r = admin.patch("/api/v1/users/erin", json={"roles": ["admin"]})
        assert r.status_code == 409
        assert r.json()["detail"] == "managed_by_provider"
        r = admin.patch("/api/v1/users/olga", json={"disabled": True})
        assert r.json()["detail"] == "cannot_disable_self"

        assert admin.patch("/api/v1/users/erin", json={"disabled": True}).status_code == 204
        assert erin.get("/api/v1/auth/me").status_code == 401  # sessions revoked
        assert admin.patch("/api/v1/users/erin", json={"disabled": False}).status_code == 204
        assert admin.delete("/api/v1/users/erin/totp").status_code == 204
    finally:
        erin.__exit__(None, None, None)
        admin.__exit__(None, None, None)


def test_operator_cannot_disable_an_oidc_admin(provider: FakeProvider) -> None:
    run_sql(
        "INSERT INTO role_permission (role, permission) VALUES ('operator', 'users.manage'),"
        " ('operator', 'users.read') ON CONFLICT DO NOTHING"
    )
    admin_provider = FakeProvider(
        claims={"sub": "admin-1", "preferred_username": "olga", "groups": ["janus-admins"]}
    )
    admin = make_client(admin_provider)
    operator = make_client(provider)
    try:
        bounce_target(sign_in(admin, admin_provider))
        bounce_target(sign_in(operator, provider))
        r = operator.patch("/api/v1/users/olga", json={"disabled": True})
        assert r.status_code == 403
        assert r.json()["detail"] == "admin_only"
    finally:
        run_sql(
            "DELETE FROM role_permission WHERE role = 'operator'"
            " AND permission IN ('users.manage', 'users.read')"
        )
        admin.__exit__(None, None, None)
        operator.__exit__(None, None, None)
