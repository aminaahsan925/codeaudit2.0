"""Sign-in orchestration: which providers work, demo sign-in, the Google flow.

Routers stay thin: they call one function here and turn the result into
cookies and a response. The session token is issued here and only ever
travels as an HttpOnly cookie.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.ratelimit import enforce_demo_login_rate_limit
from app.core.security import (
    OAuthFlow,
    constant_time_equals,
    issue_oauth_flow_cookie,
    issue_session_token,
    read_oauth_flow_cookie,
)
from app.schemas.auth import ProvidersResponse
from app.schemas.user import User
from app.services.auth.google import (
    GoogleAuthError,
    SigningKeyResolver,
    StateMismatchError,
    build_authorization_url,
    exchange_code,
    google_enabled,
    new_oauth_flow,
    verify_id_token,
)
from app.services.auth.users import create_demo_user, upsert_google_user

logger = logging.getLogger(__name__)


class SignInUnavailableError(Exception):
    """The requested sign-in method is not enabled in this deployment."""


@dataclass(frozen=True, slots=True)
class SignedIn:
    """A completed sign-in: the user and their fresh session token."""

    user: User
    session_token: str


@dataclass(frozen=True, slots=True)
class GoogleStart:
    """Where to send the browser, and the signed flow cookie to set."""

    authorization_url: str
    flow_cookie: str


def demo_login_enabled(settings: Settings) -> bool:
    """Demo sign-in works outside production, or in production only when
    DEMO_LOGIN_ENABLED is set. It never depends on Google. Sessions need a
    session secret in every case."""
    if not settings.sessions_available:
        return False
    return not settings.is_production or settings.demo_login_enabled


def available_providers(settings: Settings) -> ProvidersResponse:
    return ProvidersResponse(google=google_enabled(settings), demo=demo_login_enabled(settings))


def _session_secret(settings: Settings) -> str:
    secret = settings.session_secret
    if secret is None:
        raise SignInUnavailableError
    return secret.get_secret_value()


def _issue_session(settings: Settings, user: User) -> SignedIn:
    token = issue_session_token(
        _session_secret(settings),
        user_id=user.id,
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        demo=user.is_demo,
    )
    return SignedIn(user=user, session_token=token)


def sign_in_demo(session: Session, settings: Settings, *, client_ip: str) -> SignedIn:
    """Create a fresh demo user and sign them in.

    Each call mints a new user, so sign-ins are limited per client IP
    (RateLimitedError when over); otherwise a script could create users
    without end and reset the per-user audit limit every time."""
    if not demo_login_enabled(settings):
        raise SignInUnavailableError
    enforce_demo_login_rate_limit(session, settings, client_ip)
    user = create_demo_user(session)
    session.commit()
    return _issue_session(settings, user)


def start_google_sign_in(settings: Settings) -> GoogleStart:
    """Begin Google sign-in: new state, PKCE verifier and nonce, signed into a cookie."""
    if not google_enabled(settings):
        raise SignInUnavailableError
    flow = new_oauth_flow()
    return GoogleStart(
        authorization_url=build_authorization_url(settings, flow),
        flow_cookie=issue_oauth_flow_cookie(_session_secret(settings), flow),
    )


def _checked_flow(settings: Settings, flow_cookie: str | None, state: str | None) -> OAuthFlow:
    flow = read_oauth_flow_cookie(flow_cookie, _session_secret(settings))
    if flow is None or not constant_time_equals(state, flow.state):
        raise StateMismatchError
    return flow


def finish_google_sign_in(
    session: Session,
    client: httpx.Client,
    keys: SigningKeyResolver,
    settings: Settings,
    *,
    code: str | None,
    state: str | None,
    error: str | None,
    flow_cookie: str | None,
) -> SignedIn:
    """Finish Google sign-in. Raises GoogleAuthError (with a `reason`) on any failure.

    Order matters: Google's own `error`, then the flow cookie and state
    (constant-time), then the code exchange with the PKCE verifier, then the
    local ID token check including the nonce.
    """
    if not google_enabled(settings):
        raise GoogleAuthError
    if error is not None:
        logger.info("Google sign-in did not complete (Google returned an error)")
        raise GoogleAuthError
    flow = _checked_flow(settings, flow_cookie, state)
    if not code:
        raise GoogleAuthError
    id_token = exchange_code(client, settings, code, flow.code_verifier)
    profile = verify_id_token(
        keys, id_token, client_id=settings.google_client_id or "", nonce=flow.nonce
    )
    try:
        user = upsert_google_user(session, profile)
        session.commit()
    except SQLAlchemyError:
        session.rollback()
        logger.exception("Google sign-in failed while storing the user")
        raise GoogleAuthError from None
    return _issue_session(settings, user)
