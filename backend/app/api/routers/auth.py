"""Auth endpoints: Google sign-in, demo sign-in, CSRF token, session info.

Google sign-in is the OAuth2 code flow with PKCE (S256) and a nonce: login
sets a short-lived signed HttpOnly cookie holding state, code verifier and
nonce, then redirects to Google; the callback checks that cookie (single
use), swaps the code, verifies the ID token locally and signs the user in.
Demo sign-in creates a fresh, clearly-labelled demo user each time; it is
available outside production, or in production when DEMO_LOGIN_ENABLED,
and limited per client IP (DEMO_LOGIN_RATE_LIMIT_PER_HOUR).

Sessions travel as an HttpOnly, host-only, SameSite=Lax cookie (Secure in
production), never in a URL, a response body or JavaScript storage. Every
sign-in also sets the readable `launchaudit_csrf` cookie that state-changing
requests echo in the `X-CSRF-Token` header (see `app.core.csrf`).

The Google callback is a browser navigation, not an API call, so its
failures never surface as a raw JSON error page: the browser goes back to
`{FRONTEND_URL}/sign-in?error=<code>` with code `google_failed`,
`state_mismatch` or `email_unverified`.
"""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app.api.deps import CurrentPrincipal, DbSession, HttpClient, JwksClient, SettingsDep
from app.core.config import Settings
from app.core.errors import NotFoundError
from app.core.ratelimit import client_ip
from app.core.security import (
    CSRF_COOKIE_NAME,
    OAUTH_COOKIE_NAME,
    clear_csrf_cookie,
    clear_oauth_cookie,
    clear_session_cookie,
    is_well_formed_csrf_token,
    new_csrf_token,
    set_csrf_cookie,
    set_oauth_cookie,
    set_session_cookie,
)
from app.schemas.auth import (
    CsrfResponse,
    LogoutResponse,
    MeResponse,
    ProvidersResponse,
    SessionResponse,
    UserResponse,
)
from app.schemas.error import error_responses
from app.schemas.user import User
from app.services.auth import (
    GOOGLE_FAILED,
    GoogleAuthError,
    SignedIn,
    SignInUnavailableError,
    available_providers,
    finish_google_sign_in,
    sign_in_demo,
    start_google_sign_in,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


def _user_response(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        demo=user.is_demo,
    )


def _set_sign_in_cookies(response: Response, signed_in: SignedIn, settings: Settings) -> None:
    """Session cookie plus a fresh CSRF token (rotated on every sign-in)."""
    production = settings.is_production
    set_session_cookie(response, signed_in.session_token, production=production)
    set_csrf_cookie(response, new_csrf_token(), production=production)


@router.get("/providers", summary="Available sign-in providers")
def providers(settings: SettingsDep) -> ProvidersResponse:
    """Which sign-in options actually work in this deployment."""
    return available_providers(settings)


@router.get("/csrf", summary="Get the CSRF token")
def csrf(request: Request, response: Response, settings: SettingsDep) -> CsrfResponse:
    """Return the CSRF token and (re)set the readable `launchaudit_csrf` cookie.

    An existing well-formed token is kept, so several tabs never invalidate
    each other's token."""
    existing = request.cookies.get(CSRF_COOKIE_NAME)
    token = existing if is_well_formed_csrf_token(existing) else new_csrf_token()
    set_csrf_cookie(response, token, production=settings.is_production)
    return CsrfResponse(csrf_token=token)


@router.get(
    "/google/login",
    summary="Start Google sign-in",
    responses=error_responses(404),
    response_class=RedirectResponse,
)
def google_login(settings: SettingsDep) -> RedirectResponse:
    """Redirect the browser to Google's sign-in page (state, PKCE S256, nonce)."""
    try:
        start = start_google_sign_in(settings)
    except SignInUnavailableError:
        raise NotFoundError("Google sign-in is not configured.") from None
    response = RedirectResponse(start.authorization_url, status_code=302)
    set_oauth_cookie(response, start.flow_cookie, production=settings.is_production)
    return response


@router.get(
    "/google/callback",
    summary="Google sign-in callback",
    response_class=RedirectResponse,
)
def google_callback(
    request: Request,
    settings: SettingsDep,
    session: DbSession,
    client: HttpClient,
    keys: JwksClient,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Finish Google sign-in and send the browser back to the frontend.

    Success: session and CSRF cookies are set and the browser goes to
    `{FRONTEND_URL}/auth/callback` (no token in the URL). Failure: the browser
    goes to `{FRONTEND_URL}/sign-in?error=<code>`. The flow cookie is deleted
    either way, so it can be used only once."""
    reason = GOOGLE_FAILED
    signed_in: SignedIn | None = None
    try:
        signed_in = finish_google_sign_in(
            session,
            client,
            keys,
            settings,
            code=code,
            state=state,
            error=error,
            flow_cookie=request.cookies.get(OAUTH_COOKIE_NAME),
        )
    except GoogleAuthError as exc:
        reason = exc.reason
        logger.info("Google sign-in rejected: %s", reason)
    except Exception:
        logger.exception("Google sign-in failed during the callback")

    if signed_in is None:
        response = RedirectResponse(
            f"{settings.frontend_url}/sign-in?error={reason}", status_code=302
        )
    else:
        response = RedirectResponse(f"{settings.frontend_url}/auth/callback", status_code=302)
        _set_sign_in_cookies(response, signed_in, settings)
    clear_oauth_cookie(response, production=settings.is_production)
    return response


@router.post(
    "/demo-login",
    summary="Demo sign-in (no Google account)",
    responses=error_responses(403, 404, 429),
)
def demo_login(
    request: Request, response: Response, settings: SettingsDep, session: DbSession
) -> SessionResponse:
    """Sign in as a brand-new, clearly-labelled demo user. Sets the session
    and CSRF cookies; the session token is never in the body. Limited per
    client IP (429 rate_limited when over)."""
    try:
        signed_in = sign_in_demo(
            session, settings, client_ip=client_ip(request, settings.trusted_proxy_hops)
        )
    except SignInUnavailableError:
        raise NotFoundError("Demo sign-in is not available.") from None
    _set_sign_in_cookies(response, signed_in, settings)
    return SessionResponse(user=_user_response(signed_in.user), demo=True)


@router.post("/logout", summary="Sign out", responses=error_responses(403))
def logout(response: Response, settings: SettingsDep) -> LogoutResponse:
    """Sign out: expire the session and CSRF cookies. The token itself is
    stateless, so there is nothing else to clear server-side."""
    clear_session_cookie(response, production=settings.is_production)
    clear_csrf_cookie(response, production=settings.is_production)
    return LogoutResponse(signed_out=True)


@router.get("/me", summary="Current principal", responses=error_responses(401))
def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(
        subject=principal.subject,
        email=principal.email,
        name=principal.name,
        picture_url=principal.picture_url,
        demo=principal.demo,
    )
