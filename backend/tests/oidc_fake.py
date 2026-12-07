"""A fake OpenID provider for tests: discovery, JWKS, token and userinfo over httpx2.MockTransport.

Tokens are signed with real RSA / EC keys, so the client's checks run on real signatures.
`claims_override` and the `token_*` hooks let a test forge exactly the token it needs.
"""

import base64
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

ISSUER = "https://idp.example.test/realms/ops"
CLIENT_ID = "janus-ops"
CLIENT_SECRET = "s3cret:with&odd=chars"
REDIRECT = "https://janus.example.test/api/v1/auth/oidc/callback"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@dataclass
class FakeProvider:
    rsa_key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    ec_key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    kid: str = "k1"
    issuer: str = ISSUER
    discovery_issuer: str | None = None  # what discovery says; None = `issuer`
    claims: dict[str, Any] = field(default_factory=dict)  # extra claims in the id_token
    userinfo: dict[str, Any] | None = None
    token_status: int = 200
    token_error: str | None = None
    alg: str = "RS256"
    sign_with: Any = None  # another key, to forge a bad signature
    header_kid: str | None = "k1"
    publish_hs_key: bool = False
    # Filled in as the flow runs
    nonce: str | None = None
    challenge: str | None = None
    token_requests: list[dict[str, Any]] = field(default_factory=list)
    jwks_fetches: int = 0
    codes: dict[str, str] = field(default_factory=dict)  # code -> nonce

    # ------------------------------------------------------------------ tokens
    def id_token(self, nonce: str | None, **extra: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": "user-1234",
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "preferred_username": "Erin",
            "name": "Erin Example",
            "email": "erin@example.test",
            "groups": ["/janus-operators", "other"],
        }
        if nonce is not None:
            claims["nonce"] = nonce
        claims.update(self.claims)
        claims.update(extra)
        claims = {k: v for k, v in claims.items() if v is not None}
        headers = {"kid": self.header_kid} if self.header_kid else {}
        if self.alg == "none":
            return jwt.encode(claims, "", algorithm="none", headers=headers)
        if self.alg.startswith("HS"):
            return jwt.encode(
                claims, CLIENT_SECRET.encode() * 3, algorithm=self.alg, headers=headers
            )
        key = self.sign_with or (self.ec_key if self.alg.startswith("ES") else self.rsa_key)
        return jwt.encode(claims, key, algorithm=self.alg, headers=headers)

    def jwks(self) -> dict[str, Any]:
        rsa_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.rsa_key.public_key()))
        rsa_jwk.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        ec_jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(self.ec_key.public_key()))
        ec_jwk.update({"kid": "ec1", "use": "sig"})
        keys = [rsa_jwk, ec_jwk]
        if self.publish_hs_key:
            keys.append({"kty": "oct", "kid": self.kid, "k": _b64(CLIENT_SECRET.encode() * 3)})
        return {"keys": keys}

    # ------------------------------------------------------------------ HTTP
    def authorize(self, url: str) -> str:
        """What the provider does at /authorize: remember the nonce, hand back a code."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q["response_type"] == "code"
        assert q["client_id"] == CLIENT_ID
        assert q["code_challenge_method"] == "S256"
        self.nonce, self.challenge = q["nonce"], q["code_challenge"]
        code = f"code-{len(self.codes)}"
        self.codes[code] = q["nonce"]
        return code

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url == f"{self.issuer}/.well-known/openid-configuration":
            return httpx2.Response(
                200,
                json={
                    "issuer": self.discovery_issuer or self.issuer,
                    "authorization_endpoint": f"{self.issuer}/auth",
                    "token_endpoint": f"{self.issuer}/token",
                    "jwks_uri": f"{self.issuer}/certs",
                    "userinfo_endpoint": f"{self.issuer}/userinfo",
                },
            )
        if url == f"{self.issuer}/certs":
            self.jwks_fetches += 1
            return httpx2.Response(200, json=self.jwks())
        if url == f"{self.issuer}/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append(
                {"form": form, "authorization": request.headers.get("authorization")}
            )
            if self.token_status != 200:
                return httpx2.Response(self.token_status, json={"error": self.token_error})
            nonce = self.codes.pop(form.get("code", ""), None)
            if nonce is None:
                return httpx2.Response(400, json={"error": "invalid_grant"})
            verifier = form.get("code_verifier", "")
            if _b64(hashlib.sha256(verifier.encode()).digest()) != self.challenge:
                return httpx2.Response(400, json={"error": "invalid_grant"})
            return httpx2.Response(
                200,
                json={
                    "access_token": "at-123",
                    "token_type": "Bearer",
                    "id_token": self.id_token(nonce),
                },
            )
        if url == f"{self.issuer}/userinfo":
            if self.userinfo is None:
                return httpx2.Response(404)
            assert request.headers.get("authorization") == "Bearer at-123"
            return httpx2.Response(200, json=self.userinfo)
        return httpx2.Response(404)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handler)
