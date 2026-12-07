"""OpenID Connect sign-in: authorization code flow with PKCE (S256), state and nonce.

The flow keeps no server-side state. `start` gives the browser a random *binding* in a short-lived
cookie; state, nonce and the PKCE verifier are derived from it with HMAC-SHA256, so the callback
recomputes them from the cookie. A callback without the cookie of the browser that started the
flow (login CSRF, a stolen code) fails before the code is exchanged.

The id_token is accepted only when:
- its signature verifies with a key of the provider's JWKS (asymmetric algorithms only: never
  `none` or HS*, so the client secret can never act as a signing key);
- `iss` is the configured issuer, `aud` contains the client id (and `azp`, when present or when
  there are several audiences, is the client id), `exp`/`iat` are valid (60 s leeway);
- `nonce` is the one derived from the binding.

Claims missing from the id_token (username, groups) are read from the userinfo endpoint, whose
`sub` must match. The provider's metadata and keys are cached for an hour; an unknown `kid`
refreshes the keys at most once a minute (key rotation).
"""

import asyncio
import base64
import hashlib
import hmac
import logging
import re
import secrets
import ssl
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx2
import jwt

from janus_ops.config import Settings

log = logging.getLogger(__name__)

ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
CACHE_S = 3600
JWKS_REFRESH_MIN_S = 60
LEEWAY_S = 60
MAX_GROUPS = 256
USERNAME_RE = re.compile(r"^[a-z0-9._@-]{1,64}$")


class OidcError(Exception):
    """Sign-in through the provider failed. `code` is a stable string shown to the user."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OidcIdentity:
    issuer: str
    subject: str
    username: str
    display_name: str | None
    email: str | None
    groups: frozenset[str]  # lower-case


@dataclass(frozen=True)
class Flow:
    binding: str  # goes in the browser cookie
    state: str
    nonce: str
    verifier: str


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _derive(binding: str, label: str) -> str:
    return _b64(hmac.new(binding.encode(), label.encode(), hashlib.sha256).digest())


def flow_from(binding: str) -> Flow:
    """State, nonce and PKCE verifier (43 characters) derived from the cookie's binding."""
    return Flow(
        binding=binding,
        state=_derive(binding, "state"),
        nonce=_derive(binding, "nonce"),
        verifier=_derive(binding, "pkce"),
    )


def new_flow() -> Flow:
    return flow_from(secrets.token_urlsafe(32))


def state_matches(flow: Flow, state: str) -> bool:
    return hmac.compare_digest(flow.state.encode(), state.encode())


def challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


def normalize_groups(value: object) -> frozenset[str]:
    """A list (or a single string) of group names. Keycloak's full paths lose the leading '/'."""
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    out = {g.strip().lstrip("/").lower() for g in items if isinstance(g, str) and g.strip()}
    return frozenset(sorted(out)[:MAX_GROUPS])


def _str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def identity_from_claims(
    issuer: str, claims: dict[str, Any], username_claim: str, groups_claim: str
) -> OidcIdentity:
    subject = _str(claims.get("sub"))
    if subject is None or len(subject) > 255:
        raise OidcError("oidc_invalid_token")
    raw = _str(claims.get(username_claim))
    if raw is None:
        raise OidcError("oidc_no_username")
    username = raw.lower()
    if not USERNAME_RE.match(username):
        raise OidcError("oidc_bad_username")
    name = _str(claims.get("name"))
    email = _str(claims.get("email"))
    return OidcIdentity(
        issuer=issuer,
        subject=subject,
        username=username,
        display_name=name[:128] if name else None,
        email=email[:254] if email else None,
        groups=normalize_groups(claims.get(groups_claim)),
    )


@dataclass(frozen=True)
class SigningKey:
    kid: str | None
    alg: str | None  # the algorithm the provider published the key for, if it said
    jwk: jwt.PyJWK


def parse_jwks(raw: dict[str, Any]) -> list[SigningKey]:
    """Public signing keys of a JWKS. Symmetric (`oct`) and encryption keys are left out, and so
    is any key the library cannot load (unknown type or curve)."""
    out: list[SigningKey] = []
    for item in raw.get("keys", []) if isinstance(raw.get("keys"), list) else []:
        if not isinstance(item, dict) or item.get("kty") == "oct" or item.get("use") == "enc":
            continue
        alg = item.get("alg")
        if alg is not None and alg not in ALGORITHMS:
            continue
        try:
            key = jwt.PyJWK(item)
        except (jwt.PyJWTError, ValueError, TypeError):
            continue
        kid = item.get("kid")
        out.append(SigningKey(kid=str(kid) if kid is not None else None, alg=alg, jwk=key))
    return out


def _local_http(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")


class OidcClient:
    def __init__(
        self, settings: Settings, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        if settings.oidc_issuer is None or settings.oidc_client_id is None:
            raise ValueError("OIDC is not configured")
        self.issuer = settings.oidc_issuer
        self.client_id = settings.oidc_client_id
        self.redirect_url = settings.oidc_redirect_url or ""
        self.scopes = " ".join(settings.oidc_scopes.split())
        self.label = settings.oidc_label
        self._secret = (
            settings.oidc_client_secret.get_secret_value() if settings.oidc_client_secret else None
        )
        self._username_claim = settings.oidc_username_claim
        self._groups_claim = settings.oidc_groups_claim
        verify: ssl.SSLContext | bool = True
        if settings.oidc_ca_file:
            verify = ssl.create_default_context(cafile=str(settings.oidc_ca_file))
        self._http = httpx2.AsyncClient(
            verify=verify,
            timeout=settings.oidc_timeout_s,
            follow_redirects=False,
            transport=transport,
        )
        self._meta: tuple[dict[str, Any], float] | None = None
        self._keys: tuple[list[SigningKey], float] | None = None
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ provider
    async def _get_json(self, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            r = await self._http.get(url, **kwargs)
        except httpx2.HTTPError:
            raise OidcError("oidc_unreachable") from None
        if r.status_code != 200:
            log.warning("OIDC provider answered %s", r.status_code)
            raise OidcError("oidc_unreachable")
        try:
            body = r.json()
        except ValueError:
            raise OidcError("oidc_unreachable") from None
        if not isinstance(body, dict):
            raise OidcError("oidc_unreachable")
        return body

    def _endpoint(self, meta: dict[str, Any], name: str, required: bool = True) -> str | None:
        url = meta.get(name)
        if not isinstance(url, str) or not url:
            if required:
                raise OidcError("oidc_bad_provider")
            return None
        if not (url.startswith("https://") or _local_http(url)):
            raise OidcError("oidc_bad_provider")  # no tokens or codes over clear text
        return url

    async def metadata(self) -> dict[str, Any]:
        async with self._lock:
            if self._meta and time.monotonic() - self._meta[1] < CACHE_S:
                return self._meta[0]
            meta = await self._get_json(f"{self.issuer}/.well-known/openid-configuration")
            if str(meta.get("issuer", "")).rstrip("/") != self.issuer:
                # Discovery must name the issuer we trust (OIDC Discovery §4.3)
                log.error("OIDC discovery names another issuer")
                raise OidcError("oidc_bad_provider")
            for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                self._endpoint(meta, name)
            self._endpoint(meta, "userinfo_endpoint", required=False)
            self._meta = (meta, time.monotonic())
            return meta

    async def _jwks(self, *, refresh: bool = False) -> list[SigningKey]:
        if self._keys and not refresh and time.monotonic() - self._keys[1] < CACHE_S:
            return self._keys[0]
        if self._keys and refresh and time.monotonic() - self._keys[1] < JWKS_REFRESH_MIN_S:
            return self._keys[0]
        meta = await self.metadata()
        raw = await self._get_json(str(self._endpoint(meta, "jwks_uri")))
        keys = parse_jwks(raw)
        if not keys:
            raise OidcError("oidc_bad_provider")
        self._keys = (keys, time.monotonic())
        return keys

    async def _key_for(self, header: dict[str, Any]) -> SigningKey:
        kid = header.get("kid")
        for refresh in (False, True):
            keys = await self._jwks(refresh=refresh)
            if kid is None:
                if len(keys) == 1:
                    return keys[0]
                raise OidcError("oidc_invalid_token")  # several keys and no kid: never guess
            found = next((k for k in keys if k.kid == kid), None)
            if found is not None:
                return found
        raise OidcError("oidc_invalid_token")

    # ------------------------------------------------------------------ flow
    async def authorization_url(self, flow: Flow) -> str:
        meta = await self.metadata()
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect_url,
                "scope": self.scopes,
                "state": flow.state,
                "nonce": flow.nonce,
                "code_challenge": challenge(flow.verifier),
                "code_challenge_method": "S256",
            }
        )
        endpoint = str(self._endpoint(meta, "authorization_endpoint"))
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}"

    async def _exchange(self, flow: Flow, code: str) -> dict[str, Any]:
        meta = await self.metadata()
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_url,
            "code_verifier": flow.verifier,
        }
        extra: dict[str, Any] = {}
        if self._secret is None:
            data["client_id"] = self.client_id
        else:
            # client_secret_basic: both parts form-encoded first (RFC 6749 §2.3.1)
            extra["auth"] = httpx2.BasicAuth(
                urlencode({"": self.client_id})[1:], urlencode({"": self._secret})[1:]
            )
        try:
            r = await self._http.post(
                str(self._endpoint(meta, "token_endpoint")),
                data=data,
                headers={"Accept": "application/json"},
                **extra,
            )
        except httpx2.HTTPError:
            raise OidcError("oidc_unreachable") from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or not isinstance(body, dict):
            # The provider's error code says why (invalid_grant, invalid_client); nothing secret
            err = body.get("error") if isinstance(body, dict) else None
            log.warning("OIDC token request refused: %s", str(err)[:64] if err else r.status_code)
            raise OidcError("oidc_token_failed")
        if not isinstance(body.get("id_token"), str):
            raise OidcError("oidc_token_failed")
        return body

    async def verify_id_token(self, id_token: str, nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise OidcError("oidc_invalid_token") from None
        alg = header.get("alg")
        if alg not in ALGORITHMS:
            raise OidcError("oidc_invalid_token")
        key = await self._key_for(header)
        if key.alg is not None and key.alg != alg:
            raise OidcError("oidc_invalid_token")  # the key is published for another algorithm
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key=key.jwk.key,
                algorithms=[alg],
                audience=self.client_id,
                issuer=self.issuer,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except (jwt.PyJWTError, ValueError, TypeError):
            raise OidcError("oidc_invalid_token") from None
        aud = claims.get("aud")
        azp = claims.get("azp")
        if (isinstance(aud, list) and len(aud) > 1 and azp is None) or (
            azp is not None and azp != self.client_id
        ):
            raise OidcError("oidc_invalid_token")
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce.encode(), nonce.encode()
        ):
            raise OidcError("oidc_invalid_token")
        return claims

    async def _userinfo(self, access_token: str, subject: str) -> dict[str, Any]:
        meta = await self.metadata()
        url = self._endpoint(meta, "userinfo_endpoint", required=False)
        if url is None:
            return {}
        try:
            info = await self._get_json(url, headers={"Authorization": f"Bearer {access_token}"})
        except OidcError:
            # Not fatal: the id_token's claims decide, and a missing one is reported as such
            log.warning("OIDC userinfo unavailable")
            return {}
        if info.get("sub") != subject:
            raise OidcError("oidc_invalid_token")  # OIDC Core §5.3.2
        return info

    async def complete(self, flow: Flow, code: str) -> OidcIdentity:
        """Exchange the code, verify the id_token, read the identity and the groups."""
        tokens = await self._exchange(flow, code)
        claims = await self.verify_id_token(tokens["id_token"], flow.nonce)
        access = tokens.get("access_token")
        if (self._username_claim not in claims or self._groups_claim not in claims) and isinstance(
            access, str
        ):
            info = await self._userinfo(access, str(claims["sub"]))
            claims = {**info, **claims}  # the signed id_token wins on any conflict
        return identity_from_claims(self.issuer, claims, self._username_claim, self._groups_claim)
