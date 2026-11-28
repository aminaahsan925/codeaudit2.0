"""Google OAuth2 sign-in: authorization URL (PKCE + nonce), code exchange, ID token check.

The code exchange goes through an injected httpx.Client and the signing keys
come from an injected JWKS client, so tests use a MockTransport and a fake
key set; no test touches Google. The client secret, codes and tokens are
never logged; failures surface as one safe message plus a short reason code
the frontend sign-in page can show.

The ID token is verified locally against Google's published signing keys
(JWKS via PyJWT's PyJWKClient, which caches the key set and refetches once
when it meets an unknown key id): RS256 signature, audience, issuer, expiry,
the nonce from this sign-in attempt, and a verified email.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from functools import lru_cache
from typing import Final, Protocol
from urllib.parse import urlencode

import httpx
import jwt
from jwt import PyJWK, PyJWKClient

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import OAuthFlow, constant_time_equals

GOOGLE_AUTH_URL: Final = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_CODE_EXCHANGE_URL: Final = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS_URL: Final = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_SCOPES: Final = "openid email profile"
GOOGLE_ISSUERS: Final = frozenset({"https://accounts.google.com", "accounts.google.com"})
CALLBACK_PATH: Final = "/api/auth/google/callback"
JWKS_TIMEOUT_SECONDS: Final = 10.0
JWKS_CACHE_SECONDS: Final = 3600.0

# Reason codes sent to `{frontend_url}/sign-in?error=<code>`.
GOOGLE_FAILED: Final = "google_failed"
STATE_MISMATCH: Final = "state_mismatch"
EMAIL_UNVERIFIED: Final = "email_unverified"


class GoogleAuthError(AppError):
    """Google sign-in failed. The message is safe to show the user; `reason`
    is the short code the sign-in page receives."""

    reason: str = GOOGLE_FAILED

    def __init__(self, reason: str | None = None) -> None:
        super().__init__("Sign-in failed. Try again.")
        if reason is not None:
            self.reason = reason


class StateMismatchError(GoogleAuthError):
    reason = STATE_MISMATCH


class EmailUnverifiedError(GoogleAuthError):
    reason = EMAIL_UNVERIFIED


class SigningKeyResolver(Protocol):
    """Finds the public key for a JWT (PyJWKClient, or a fake in tests)."""

    def get_signing_key_from_jwt(self, token: str) -> PyJWK: ...


@lru_cache(maxsize=1)
def google_jwks_client() -> PyJWKClient:
    """The process-wide Google key set client (keys cached for an hour)."""
    return PyJWKClient(
        GOOGLE_JWKS_URL,
        cache_jwk_set=True,
        lifespan=JWKS_CACHE_SECONDS,
        timeout=JWKS_TIMEOUT_SECONDS,
    )


@dataclass(frozen=True, slots=True)
class GoogleProfile:
    """The verified identity Google returned for a signed-in user."""

    sub: str
    email: str
    name: str | None
    picture: str | None


def google_enabled(settings: Settings) -> bool:
    """Google sign-in works: client id, client secret and a session secret are set.

    The redirect URI is optional; it defaults to the frontend origin.
    """
    return bool(
        settings.google_client_id
        and settings.google_client_secret is not None
        and settings.google_client_secret.get_secret_value()
        and settings.session_secret is not None
    )


def redirect_uri(settings: Settings) -> str:
    """Where Google sends the browser back to.

    GOOGLE_REDIRECT_URI when set; otherwise the callback on the frontend
    origin, which the frontend proxies to this API.
    """
    return settings.google_redirect_uri or f"{settings.frontend_url}{CALLBACK_PATH}"


def new_oauth_flow() -> OAuthFlow:
    """Fresh state, PKCE code verifier (86 chars) and nonce for one sign-in."""
    return OAuthFlow(
        state=secrets.token_urlsafe(32),
        code_verifier=secrets.token_urlsafe(64),
        nonce=secrets.token_urlsafe(32),
    )


def pkce_challenge(code_verifier: str) -> str:
    """The S256 PKCE code challenge: BASE64URL(SHA256(verifier)) without padding."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_authorization_url(settings: Settings, flow: OAuthFlow) -> str:
    """The Google sign-in URL the browser is sent to."""
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri(settings),
        "response_type": "code",
        "scope": GOOGLE_SCOPES,
        "state": flow.state,
        "nonce": flow.nonce,
        "code_challenge": pkce_challenge(flow.code_verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_code(client: httpx.Client, settings: Settings, code: str, code_verifier: str) -> str:
    """Swap an authorization code (plus the PKCE verifier) for an ID token."""
    secret = settings.google_client_secret
    try:
        response = client.post(
            GOOGLE_CODE_EXCHANGE_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id or "",
                "client_secret": secret.get_secret_value() if secret is not None else "",
                "redirect_uri": redirect_uri(settings),
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError:
        raise GoogleAuthError from None
    if response.status_code != 200:
        raise GoogleAuthError
    try:
        payload = response.json()
    except ValueError:
        raise GoogleAuthError from None
    id_token = payload.get("id_token") if isinstance(payload, dict) else None
    if not isinstance(id_token, str) or not id_token:
        raise GoogleAuthError
    return id_token


def verify_id_token(
    keys: SigningKeyResolver, id_token: str, *, client_id: str, nonce: str
) -> GoogleProfile:
    """Verify a Google ID token locally and return the profile it attests to.

    Checks the RS256 signature with the key the token names, the audience is
    this app, the issuer is Google, the token has not expired, the nonce is
    the one this sign-in attempt sent, and the email is verified.
    """
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError:
        raise GoogleAuthError from None
    if header.get("alg") != "RS256":
        raise GoogleAuthError
    try:
        signing_key = keys.get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=GOOGLE_ISSUERS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError:  # includes PyJWKClientError (unknown key, fetch failure)
        raise GoogleAuthError from None
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not constant_time_equals(token_nonce, nonce):
        raise GoogleAuthError
    if claims.get("email_verified") not in (True, "true"):
        raise EmailUnverifiedError
    sub = claims.get("sub")
    email = claims.get("email")
    if not isinstance(sub, str) or not sub or not isinstance(email, str) or not email:
        raise GoogleAuthError
    name = claims.get("name")
    picture = claims.get("picture")
    return GoogleProfile(
        sub=sub,
        email=email,
        name=name if isinstance(name, str) else None,
        picture=picture if isinstance(picture, str) else None,
    )
