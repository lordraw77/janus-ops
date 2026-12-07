"""OpenID Connect client: flow binding, id_token checks, claims, configuration. No database."""

import asyncio
import base64
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import ValidationError

from janus_ops.auth import oidc
from janus_ops.auth.oidc import OidcClient, OidcError

from .conftest import make_settings
from .oidc_fake import CLIENT_ID, CLIENT_SECRET, ISSUER, REDIRECT, FakeProvider


def oidc_settings(**overrides: Any) -> Any:
    values: dict[str, Any] = {
        "oidc_issuer": ISSUER,
        "oidc_client_id": CLIENT_ID,
        "oidc_client_secret": CLIENT_SECRET,
        "oidc_redirect_url": REDIRECT,
    }
    values.update(overrides)
    return make_settings(**values)


def sign_in(provider: FakeProvider, **overrides: Any) -> oidc.OidcIdentity:
    """Start, let the provider 'authorize', then complete. Returns the identity."""

    async def go() -> oidc.OidcIdentity:
        client = OidcClient(oidc_settings(**overrides), transport=provider.transport())
        try:
            flow = oidc.new_flow()
            code = provider.authorize(await client.authorization_url(flow))
            return await client.complete(flow, code)
        finally:
            await client.close()

    return asyncio.run(go())


def fails(provider: FakeProvider, **overrides: Any) -> str:
    with pytest.raises(OidcError) as exc:
        sign_in(provider, **overrides)
    return exc.value.code


# ---------------------------------------------------------------- flow binding
def test_flow_is_derived_from_the_binding() -> None:
    a = oidc.new_flow()
    again = oidc.flow_from(a.binding)
    assert again == a
    assert len({a.state, a.nonce, a.verifier}) == 3
    assert 43 <= len(a.verifier) <= 128
    assert oidc.state_matches(a, a.state)
    assert not oidc.state_matches(a, oidc.new_flow().state)
    assert not oidc.state_matches(a, "")


def test_challenge_is_s256() -> None:
    # RFC 7636 appendix B
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert oidc.challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_authorization_url() -> None:
    provider = FakeProvider()

    async def go() -> str:
        client = OidcClient(
            oidc_settings(oidc_scopes="openid  profile groups"), provider.transport()
        )
        try:
            return await client.authorization_url(oidc.flow_from("b"))
        finally:
            await client.close()

    url = asyncio.run(go())
    assert url.startswith(f"{ISSUER}/auth?")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    flow = oidc.flow_from("b")
    assert q == {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "scope": "openid profile groups",
        "state": flow.state,
        "nonce": flow.nonce,
        "code_challenge": oidc.challenge(flow.verifier),
        "code_challenge_method": "S256",
    }
    assert flow.verifier not in url


# ---------------------------------------------------------------- happy paths
def test_sign_in_with_a_confidential_client() -> None:
    provider = FakeProvider()
    identity = sign_in(provider)
    assert identity == oidc.OidcIdentity(
        issuer=ISSUER,
        subject="user-1234",
        username="erin",
        display_name="Erin Example",
        email="erin@example.test",
        groups=frozenset({"janus-operators", "other"}),
    )
    req = provider.token_requests[0]
    assert "client_id" not in req["form"]  # sent with basic auth instead
    user, _, secret = base64.b64decode(req["authorization"].split()[1]).decode().partition(":")
    assert (unquote(user), unquote(secret)) == (CLIENT_ID, CLIENT_SECRET)
    assert req["form"]["redirect_uri"] == REDIRECT
    assert req["form"]["grant_type"] == "authorization_code"


def test_public_client_sends_client_id_and_no_basic_auth() -> None:
    provider = FakeProvider()
    sign_in(provider, oidc_client_secret=None)
    req = provider.token_requests[0]
    assert req["authorization"] is None
    assert req["form"]["client_id"] == CLIENT_ID


def test_ec_signed_token_is_accepted() -> None:
    provider = FakeProvider(alg="ES256", header_kid="ec1")
    assert sign_in(provider).username == "erin"


def test_missing_claims_are_read_from_userinfo() -> None:
    provider = FakeProvider(
        claims={"groups": None, "preferred_username": None},
        userinfo={"sub": "user-1234", "preferred_username": "erin2", "groups": ["janus-admins"]},
    )
    identity = sign_in(provider)
    assert identity.username == "erin2"
    assert identity.groups == {"janus-admins"}


def test_userinfo_for_another_subject_is_refused() -> None:
    provider = FakeProvider(
        claims={"groups": None},
        userinfo={"sub": "someone-else", "groups": ["janus-admins"]},
    )
    assert fails(provider) == "oidc_invalid_token"


def test_custom_claims() -> None:
    provider = FakeProvider(claims={"upn": "Ops.Lead@corp", "roles": "janus-admins"})
    identity = sign_in(provider, oidc_username_claim="upn", oidc_groups_claim="roles")
    assert identity.username == "ops.lead@corp"
    assert identity.groups == {"janus-admins"}


def test_rotated_key_is_fetched_again() -> None:
    provider = FakeProvider()
    sign_in(provider)
    assert provider.jwks_fetches == 1
    # The provider rotates: new key, new kid. The cached set does not have it.
    provider.rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    provider.kid = provider.header_kid = "k2"

    async def go() -> str:
        client = OidcClient(oidc_settings(), transport=provider.transport())
        try:
            flow = oidc.new_flow()
            code = provider.authorize(await client.authorization_url(flow))
            await client.complete(flow, code)  # first sign-in fills the cache with k2
            client._keys = (client._keys[0], client._keys[1] - 120)  # type: ignore[index]
            provider.rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            provider.kid = provider.header_kid = "k3"
            flow = oidc.new_flow()
            code = provider.authorize(await client.authorization_url(flow))
            return (await client.complete(flow, code)).username
        finally:
            await client.close()

    assert asyncio.run(go()) == "erin"
    assert provider.jwks_fetches == 3


# ---------------------------------------------------------------- refused tokens
@pytest.mark.parametrize(
    ("provider", "code"),
    [
        (FakeProvider(claims={"aud": "another-client"}), "oidc_invalid_token"),
        (FakeProvider(claims={"iss": "https://evil.example.test"}), "oidc_invalid_token"),
        (FakeProvider(claims={"exp": 1000, "iat": 900}), "oidc_invalid_token"),
        (FakeProvider(claims={"nonce": "replayed"}), "oidc_invalid_token"),
        (FakeProvider(claims={"azp": "another-client"}), "oidc_invalid_token"),
        (FakeProvider(claims={"aud": [CLIENT_ID, "other"]}), "oidc_invalid_token"),
        (FakeProvider(claims={"sub": None}), "oidc_invalid_token"),
        (FakeProvider(alg="none"), "oidc_invalid_token"),
        (FakeProvider(alg="HS256"), "oidc_invalid_token"),
        (FakeProvider(alg="HS256", publish_hs_key=True), "oidc_invalid_token"),
        (FakeProvider(alg="RS384"), "oidc_invalid_token"),  # key published for RS256 only
        (FakeProvider(header_kid="unknown"), "oidc_invalid_token"),
        (FakeProvider(header_kid=None), "oidc_invalid_token"),  # two keys and no kid
        (
            FakeProvider(sign_with=rsa.generate_private_key(public_exponent=65537, key_size=2048)),
            "oidc_invalid_token",
        ),
        (FakeProvider(claims={"preferred_username": None}), "oidc_no_username"),
        (FakeProvider(claims={"preferred_username": "bad name"}), "oidc_bad_username"),
        (FakeProvider(claims={"preferred_username": "(uid=*)"}), "oidc_bad_username"),
        (FakeProvider(token_status=401, token_error="invalid_client"), "oidc_token_failed"),
        (FakeProvider(discovery_issuer="https://other.example.test"), "oidc_bad_provider"),
    ],
)
def test_refused(provider: FakeProvider, code: str) -> None:
    assert fails(provider) == code


def test_azp_equal_to_client_id_with_several_audiences_is_accepted() -> None:
    provider = FakeProvider(claims={"aud": [CLIENT_ID, "other"], "azp": CLIENT_ID})
    assert sign_in(provider).username == "erin"


def test_code_is_tied_to_the_verifier() -> None:
    provider = FakeProvider()

    async def go() -> None:
        client = OidcClient(oidc_settings(), transport=provider.transport())
        try:
            flow = oidc.new_flow()
            code = provider.authorize(await client.authorization_url(flow))
            # The code reaches someone with another browser (another binding)
            await client.complete(oidc.new_flow(), code)
        finally:
            await client.close()

    with pytest.raises(OidcError) as exc:
        asyncio.run(go())
    assert exc.value.code == "oidc_token_failed"


def test_unreachable_provider() -> None:
    async def go() -> None:
        import httpx2

        def boom(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down")

        client = OidcClient(oidc_settings(), transport=httpx2.MockTransport(boom))
        try:
            await client.authorization_url(oidc.new_flow())
        finally:
            await client.close()

    with pytest.raises(OidcError) as exc:
        asyncio.run(go())
    assert exc.value.code == "oidc_unreachable"


# ---------------------------------------------------------------- claims and keys
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (["/Janus-Admins", "/team/ops", " x "], {"janus-admins", "team/ops", "x"}),
        ("janus-admins", {"janus-admins"}),
        ([1, None, "", "ok"], {"ok"}),
        (None, set()),
        ({"a": 1}, set()),
    ],
)
def test_normalize_groups(value: object, expected: set[str]) -> None:
    assert oidc.normalize_groups(value) == expected


def test_groups_are_capped() -> None:
    assert len(oidc.normalize_groups([f"g{i}" for i in range(1000)])) == oidc.MAX_GROUPS


def test_parse_jwks_skips_symmetric_encryption_and_broken_keys() -> None:
    provider = FakeProvider(publish_hs_key=True)
    raw = provider.jwks()
    raw["keys"].append({**raw["keys"][0], "kid": "enc", "use": "enc"})
    raw["keys"].append({"kty": "RSA", "kid": "broken"})
    raw["keys"].append({**raw["keys"][0], "kid": "hs-alg", "alg": "HS256"})
    keys = oidc.parse_jwks(raw)
    assert [(k.kid, k.alg) for k in keys] == [("k1", "RS256"), ("ec1", None)]
    assert oidc.parse_jwks({"keys": "nope"}) == []


# ---------------------------------------------------------------- configuration
def test_oidc_off_by_default() -> None:
    assert make_settings().oidc_enabled is False
    assert make_settings(oidc_issuer="").oidc_enabled is False


def test_oidc_settings_complete() -> None:
    s = oidc_settings(oidc_issuer=f"{ISSUER}/")
    assert s.oidc_enabled
    assert s.oidc_issuer == ISSUER  # trailing slash dropped


@pytest.mark.parametrize(
    "overrides",
    [
        {"oidc_client_id": None},
        {"oidc_redirect_url": None},
        {"oidc_issuer": "http://idp.example.test"},
        {"oidc_issuer": "http://localhost.evil.test"},
        {"oidc_issuer": "https://idp.example.test/?x=1"},
        {"oidc_redirect_url": "ftp://janus.example.test/cb"},
        {"oidc_scopes": "profile email"},
        {"oidc_username_claim": "a b"},
    ],
)
def test_oidc_settings_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        oidc_settings(**overrides)


def test_local_http_issuer_is_allowed() -> None:
    assert oidc_settings(oidc_issuer="http://127.0.0.1:8080/realms/x").oidc_enabled
